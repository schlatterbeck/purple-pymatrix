#include "pgi-private.h"

struct _PgiConnection {
    GObject parent_instance;
    PgiAccount *account;
};

G_DEFINE_FINAL_TYPE(PgiConnection, pgi_connection, G_TYPE_OBJECT)

enum { PROP_ACCOUNT = 1, N_PROPS };
static GParamSpec *properties[N_PROPS];

static void
pgi_connection_set_property(GObject *object, guint id, const GValue *value, GParamSpec *pspec)
{
    PgiConnection *self = PGI_CONNECTION(object);

    switch (id) {
    case PROP_ACCOUNT:
        g_set_object(&self->account, g_value_get_object(value));
        break;
    default:
        G_OBJECT_WARN_INVALID_PROPERTY_ID(object, id, pspec);
    }
}

static void
pgi_connection_get_property(GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
    PgiConnection *self = PGI_CONNECTION(object);

    switch (id) {
    case PROP_ACCOUNT:
        g_value_set_object(value, self->account);
        break;
    default:
        G_OBJECT_WARN_INVALID_PROPERTY_ID(object, id, pspec);
    }
}

static void
pgi_connection_dispose(GObject *object)
{
    g_clear_object(&PGI_CONNECTION(object)->account);
    G_OBJECT_CLASS(pgi_connection_parent_class)->dispose(object);
}

static void
pgi_connection_class_init(PgiConnectionClass *klass)
{
    GObjectClass *object_class = G_OBJECT_CLASS(klass);

    object_class->set_property = pgi_connection_set_property;
    object_class->get_property = pgi_connection_get_property;
    object_class->dispose = pgi_connection_dispose;

    properties[PROP_ACCOUNT] = g_param_spec_object(
        "account", NULL, NULL, PGI_TYPE_ACCOUNT,
        G_PARAM_READWRITE | G_PARAM_CONSTRUCT_ONLY | G_PARAM_STATIC_STRINGS);
    g_object_class_install_properties(object_class, N_PROPS, properties);
}

static void
pgi_connection_init(PgiConnection *self)
{
}

/**
 * pgi_connection_new:
 * @account: the account the connection belongs to
 *
 * Returns: (transfer full): a new #PgiConnection for @account's current connection
 */
PgiConnection *
pgi_connection_new(PgiAccount *account)
{
    return g_object_new(PGI_TYPE_CONNECTION, "account", account, NULL);
}

PgiConnection *
pgi_connection_new_from_purple(PurpleConnection *gc)
{
    g_autoptr(PgiAccount) account = pgi_account_new_from_purple(purple_connection_get_account(gc));

    return pgi_connection_new(account);
}

/**
 * pgi_connection_get_account:
 * @self: a #PgiConnection
 *
 * Returns: (transfer none): the owning account
 */
PgiAccount *
pgi_connection_get_account(PgiConnection *self)
{
    g_return_val_if_fail(PGI_IS_CONNECTION(self), NULL);
    return self->account;
}

PurpleConnection *
pgi_connection_resolve(PgiConnection *self, GError **error)
{
    PurpleAccount *account = pgi_account_resolve(self->account, error);
    PurpleConnection *gc;

    if (account == NULL)
        return NULL;
    gc = purple_account_get_connection(account);
    if (gc == NULL) {
        g_set_error(error, PGI_ERROR, PGI_ERROR_NOT_CONNECTED,
                    "account %s has no active connection", pgi_account_get_username(self->account));
    }
    return gc;
}

static PurpleMessageFlags
to_purple_flags(PgiMessageFlags flags)
{
    PurpleMessageFlags out = 0;

    if (flags & PGI_MESSAGE_SEND) out |= PURPLE_MESSAGE_SEND;
    if (flags & PGI_MESSAGE_RECV) out |= PURPLE_MESSAGE_RECV;
    if (flags & PGI_MESSAGE_SYSTEM) out |= PURPLE_MESSAGE_SYSTEM;
    if (flags & PGI_MESSAGE_NICK) out |= PURPLE_MESSAGE_NICK;
    if (flags & PGI_MESSAGE_NO_LOG) out |= PURPLE_MESSAGE_NO_LOG;
    if (flags & PGI_MESSAGE_ERROR) out |= PURPLE_MESSAGE_ERROR;
    if (flags & PGI_MESSAGE_DELAYED) out |= PURPLE_MESSAGE_DELAYED;
    return out;
}

/**
 * pgi_connection_set_state:
 * @self: a #PgiConnection
 * @state: the new state
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_set_state(PgiConnection *self, PgiConnectionState state, GError **error)
{
    PurpleConnection *gc;
    PurpleConnectionState purple_state;

    g_return_val_if_fail(PGI_IS_CONNECTION(self), FALSE);
    gc = pgi_connection_resolve(self, error);
    if (gc == NULL)
        return FALSE;

    switch (state) {
    case PGI_CONNECTION_STATE_DISCONNECTED: purple_state = PURPLE_DISCONNECTED; break;
    case PGI_CONNECTION_STATE_CONNECTED: purple_state = PURPLE_CONNECTED; break;
    case PGI_CONNECTION_STATE_CONNECTING: purple_state = PURPLE_CONNECTING; break;
    default:
        g_set_error(error, PGI_ERROR, PGI_ERROR_INVALID_ARGUMENT, "invalid state %d", state);
        return FALSE;
    }
    purple_connection_set_state(gc, purple_state);
    return TRUE;
}

/**
 * pgi_connection_update_progress:
 * @self: a #PgiConnection
 * @text: status text shown while connecting
 * @step: current step, 0-based
 * @count: total number of steps, at least 2
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_update_progress(PgiConnection *self, const char *text, gsize step, gsize count,
                               GError **error)
{
    PurpleConnection *gc;

    g_return_val_if_fail(PGI_IS_CONNECTION(self), FALSE);
    g_return_val_if_fail(count >= 2 && step < count, FALSE);
    gc = pgi_connection_resolve(self, error);
    if (gc == NULL)
        return FALSE;
    purple_connection_update_progress(gc, text, step, count);
    return TRUE;
}

/**
 * pgi_connection_report_error:
 * @self: a #PgiConnection
 * @reason: why the connection failed
 * @description: human readable description shown to the user
 * @error: return location for a #GError
 *
 * Reports a fatal (or, for %PGI_CONNECTION_ERROR_NETWORK, temporary) error.
 * libpurple disconnects the account afterwards.
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_report_error(PgiConnection *self, PgiConnectionError reason,
                            const char *description, GError **error)
{
    PurpleConnection *gc;
    PurpleConnectionError purple_reason;

    g_return_val_if_fail(PGI_IS_CONNECTION(self), FALSE);
    gc = pgi_connection_resolve(self, error);
    if (gc == NULL)
        return FALSE;

    switch (reason) {
    case PGI_CONNECTION_ERROR_NETWORK: purple_reason = PURPLE_CONNECTION_ERROR_NETWORK_ERROR; break;
    case PGI_CONNECTION_ERROR_INVALID_USERNAME: purple_reason = PURPLE_CONNECTION_ERROR_INVALID_USERNAME; break;
    case PGI_CONNECTION_ERROR_AUTHENTICATION_FAILED: purple_reason = PURPLE_CONNECTION_ERROR_AUTHENTICATION_FAILED; break;
    case PGI_CONNECTION_ERROR_AUTHENTICATION_IMPOSSIBLE: purple_reason = PURPLE_CONNECTION_ERROR_AUTHENTICATION_IMPOSSIBLE; break;
    case PGI_CONNECTION_ERROR_ENCRYPTION: purple_reason = PURPLE_CONNECTION_ERROR_ENCRYPTION_ERROR; break;
    case PGI_CONNECTION_ERROR_INVALID_SETTINGS: purple_reason = PURPLE_CONNECTION_ERROR_INVALID_SETTINGS; break;
    default: purple_reason = PURPLE_CONNECTION_ERROR_OTHER_ERROR; break;
    }
    purple_connection_error_reason(gc, purple_reason, description);
    return TRUE;
}

/**
 * pgi_connection_got_im:
 * @self: a #PgiConnection
 * @who: sender
 * @message: message text (libpurple HTML subset)
 * @flags: message flags
 * @mtime: UNIX timestamp of the message
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_got_im(PgiConnection *self, const char *who, const char *message,
                      PgiMessageFlags flags, gint64 mtime, GError **error)
{
    PurpleConnection *gc;

    g_return_val_if_fail(PGI_IS_CONNECTION(self), FALSE);
    gc = pgi_connection_resolve(self, error);
    if (gc == NULL)
        return FALSE;
    serv_got_im(gc, who, message, to_purple_flags(flags), (time_t)mtime);
    return TRUE;
}

/**
 * pgi_connection_got_joined_chat:
 * @self: a #PgiConnection
 * @chat_id: id chosen by the protocol, unique per connection
 * @name: chat name
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_got_joined_chat(PgiConnection *self, int chat_id, const char *name, GError **error)
{
    PurpleConnection *gc;

    g_return_val_if_fail(PGI_IS_CONNECTION(self), FALSE);
    gc = pgi_connection_resolve(self, error);
    if (gc == NULL)
        return FALSE;
    serv_got_joined_chat(gc, chat_id, name);
    return TRUE;
}

/**
 * pgi_connection_got_chat_in:
 * @self: a #PgiConnection
 * @chat_id: id passed to pgi_connection_got_joined_chat()
 * @who: sender
 * @message: message text (libpurple HTML subset)
 * @flags: message flags
 * @mtime: UNIX timestamp of the message
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_got_chat_in(PgiConnection *self, int chat_id, const char *who,
                           const char *message, PgiMessageFlags flags, gint64 mtime,
                           GError **error)
{
    PurpleConnection *gc;

    g_return_val_if_fail(PGI_IS_CONNECTION(self), FALSE);
    gc = pgi_connection_resolve(self, error);
    if (gc == NULL)
        return FALSE;
    serv_got_chat_in(gc, chat_id, who, to_purple_flags(flags), message, (time_t)mtime);
    return TRUE;
}

/**
 * pgi_connection_got_chat_left:
 * @self: a #PgiConnection
 * @chat_id: id passed to pgi_connection_got_joined_chat()
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_got_chat_left(PgiConnection *self, int chat_id, GError **error)
{
    PurpleConnection *gc;

    g_return_val_if_fail(PGI_IS_CONNECTION(self), FALSE);
    gc = pgi_connection_resolve(self, error);
    if (gc == NULL)
        return FALSE;
    serv_got_chat_left(gc, chat_id);
    return TRUE;
}
