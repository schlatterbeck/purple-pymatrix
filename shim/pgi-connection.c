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

/* Resolves the connection or returns FALSE with @error set. */
#define RESOLVE(self, error, gc)                      \
    PurpleConnection *gc;                              \
    g_return_val_if_fail(PGI_IS_CONNECTION(self), FALSE); \
    gc = pgi_connection_resolve(self, error);          \
    if (gc == NULL)                                    \
        return FALSE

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
    if (flags & PGI_MESSAGE_REMOTE_SEND) out |= PURPLE_MESSAGE_REMOTE_SEND;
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
 * pgi_connection_set_display_name:
 * @self: a #PgiConnection
 * @name: how the local user appears in conversations (instead of the account name)
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_set_display_name(PgiConnection *self, const char *name, GError **error)
{
    RESOLVE(self, error, gc);
    purple_connection_set_display_name(gc, name);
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
 * pgi_connection_im_write:
 * @self: a #PgiConnection
 * @conversation: the person the conversation is with (creates the conversation when needed)
 * @who: who wrote the message (this account's display name for our own messages)
 * @message: message text (libpurple HTML subset)
 * @flags: message flags; %PGI_MESSAGE_SEND marks a message of ours
 * @mtime: UNIX timestamp of the message
 * @error: return location for a #GError
 *
 * Writes a message into an IM conversation without libpurple's "this came from somebody else" handling
 * (serv_got_im() marks every message as received, which shows our own messages as if they were theirs).
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_im_write(PgiConnection *self, const char *conversation, const char *who,
                        const char *message, PgiMessageFlags flags, gint64 mtime, GError **error)
{
    PurpleConnection *gc;
    PurpleAccount *account;
    PurpleConversation *conv;

    g_return_val_if_fail(PGI_IS_CONNECTION(self), FALSE);
    gc = pgi_connection_resolve(self, error);
    if (gc == NULL)
        return FALSE;
    account = purple_connection_get_account(gc);
    conv = purple_find_conversation_with_account(PURPLE_CONV_TYPE_IM, conversation, account);
    if (conv == NULL)
        conv = purple_conversation_new(PURPLE_CONV_TYPE_IM, account, conversation);
    purple_conv_im_write(PURPLE_CONV_IM(conv), who, message, to_purple_flags(flags), (time_t)mtime);
    return TRUE;
}

/**
 * pgi_connection_add_image:
 * @self: a #PgiConnection
 * @path: a file with an image (PNG, JPEG, GIF, SVG, ...)
 * @error: return location for a #GError
 *
 * Puts an image file into libpurple's image store, so that a conversation can show it with
 * ``<IMG ID="...">``. Release it with pgi_connection_release_image() after the message was written.
 *
 * Returns: the image id, or 0 when the file cannot be read
 */
int
pgi_connection_add_image(PgiConnection *self, const char *path, GError **error)
{
    gchar *data = NULL;
    gsize len = 0;
    int id;

    g_return_val_if_fail(PGI_IS_CONNECTION(self), 0);
    if (pgi_connection_resolve(self, error) == NULL)
        return 0;
    if (!g_file_get_contents(path, &data, &len, NULL) || len == 0) {
        g_free(data);
        return 0;
    }
    id = purple_imgstore_add_with_id(data, len, path); /* takes the data */
    return id;
}

/**
 * pgi_connection_release_image:
 * @self: a #PgiConnection
 * @image_id: an id from pgi_connection_add_image()
 *
 * Drops the reference of pgi_connection_add_image(); the conversation keeps the image while it shows it.
 */
void
pgi_connection_release_image(PgiConnection *self, int image_id)
{
    if (image_id > 0)
        purple_imgstore_unref_by_id(image_id);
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

/* -- helpers ------------------------------------------------------------------ */
static PurpleConvChat *
find_chat(PurpleConnection *gc, int chat_id, GError **error)
{
    PurpleConversation *conv = purple_find_chat(gc, chat_id);

    if (conv == NULL) {
        g_set_error(error, PGI_ERROR, PGI_ERROR_NO_CHAT, "no open chat with id %d", chat_id);
        return NULL;
    }
    return PURPLE_CONV_CHAT(conv);
}


/**
 * pgi_connection_got_chat_invite:
 * @self: a #PgiConnection
 * @name: name of the room shown in the invitation
 * @inviter: who invited the user
 * @message: (nullable): text shown with the invitation
 * @room: the room to join when the user accepts (passed to join_chat, or to reject_chat when declined)
 * @error: return location for a #GError
 *
 * Asks the user whether to join a room (libpurple shows an accept/decline dialog).
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_got_chat_invite(PgiConnection *self, const char *name, const char *inviter,
                               const char *message, const char *room, GError **error)
{
    GHashTable *components;

    RESOLVE(self, error, gc);
    components = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
    g_hash_table_insert(components, g_strdup("room"), g_strdup(room));
    serv_got_chat_invite(gc, name, inviter, message, components); /* takes the table */
    return TRUE;
}

/**
 * pgi_connection_got_join_chat_failed:
 * @self: a #PgiConnection
 * @room: the room that was requested
 * @error: return location for a #GError
 *
 * Tells libpurple that a join request failed (fires the chat-join-failed signal).
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_got_join_chat_failed(PgiConnection *self, const char *room, GError **error)
{
    GHashTable *components;

    RESOLVE(self, error, gc);
    components = g_hash_table_new(g_str_hash, g_str_equal);
    g_hash_table_insert(components, (gpointer)"room", (gpointer)room);
    purple_serv_got_join_chat_failed(gc, components);
    g_hash_table_destroy(components);
    return TRUE;
}

/**
 * pgi_connection_notify_error:
 * @self: a #PgiConnection
 * @title: window title
 * @primary: main text
 * @secondary: (nullable): detail text
 * @error: return location for a #GError
 *
 * Shows an error to the user.
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_notify_error(PgiConnection *self, const char *title, const char *primary,
                            const char *secondary, GError **error)
{
    RESOLVE(self, error, gc);
    purple_notify_error(gc, title, primary, secondary);
    return TRUE;
}

/**
 * pgi_connection_im_write_system:
 * @self: a #PgiConnection
 * @who: the other user of the IM conversation (created if needed)
 * @text: text (libpurple HTML subset)
 * @flags: extra flags, e.g. %PGI_MESSAGE_ERROR (the line is a system line either way)
 * @mtime: UNIX timestamp
 * @error: return location for a #GError
 *
 * Writes a system line into an IM conversation.
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_im_write_system(PgiConnection *self, const char *who, const char *text,
                               PgiMessageFlags flags, gint64 mtime, GError **error)
{
    PurpleAccount *account;
    PurpleConversation *conv;

    RESOLVE(self, error, gc);
    account = purple_connection_get_account(gc);
    conv = purple_find_conversation_with_account(PURPLE_CONV_TYPE_IM, who, account);
    if (conv == NULL)
        conv = purple_conversation_new(PURPLE_CONV_TYPE_IM, account, who);
    purple_conv_im_write(PURPLE_CONV_IM(conv), NULL, text, to_purple_flags(flags) | PURPLE_MESSAGE_SYSTEM,
                         (time_t)mtime);
    return TRUE;
}

/**
 * pgi_connection_chat_write_system:
 * @self: a #PgiConnection
 * @chat_id: id passed to pgi_connection_got_joined_chat()
 * @text: text (libpurple HTML subset)
 * @flags: extra flags, e.g. %PGI_MESSAGE_ERROR (the line is a system line either way)
 * @mtime: UNIX timestamp
 * @error: return location for a #GError
 *
 * Writes a system line into a chat.
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_chat_write_system(PgiConnection *self, int chat_id, const char *text,
                                 PgiMessageFlags flags, gint64 mtime, GError **error)
{
    PurpleConvChat *chat;

    RESOLVE(self, error, gc);
    chat = find_chat(gc, chat_id, error);
    if (chat == NULL)
        return FALSE;
    purple_conv_chat_write(chat, "", text, to_purple_flags(flags) | PURPLE_MESSAGE_SYSTEM, (time_t)mtime);
    return TRUE;
}

/**
 * pgi_connection_chat_set_topic:
 * @self: a #PgiConnection
 * @chat_id: chat id
 * @who: (nullable): who set the topic
 * @topic: (nullable): the topic
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_chat_set_topic(PgiConnection *self, int chat_id, const char *who,
                              const char *topic, GError **error)
{
    PurpleConvChat *chat;

    RESOLVE(self, error, gc);
    chat = find_chat(gc, chat_id, error);
    if (chat == NULL)
        return FALSE;
    purple_conv_chat_set_topic(chat, who, topic);
    return TRUE;
}

/**
 * pgi_connection_chat_set_nick:
 * @self: a #PgiConnection
 * @chat_id: chat id
 * @nick: the local user's name in this chat
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_chat_set_nick(PgiConnection *self, int chat_id, const char *nick, GError **error)
{
    PurpleConvChat *chat;

    RESOLVE(self, error, gc);
    chat = find_chat(gc, chat_id, error);
    if (chat == NULL)
        return FALSE;
    purple_conv_chat_set_nick(chat, nick);
    return TRUE;
}

/**
 * pgi_connection_chat_add_user:
 * @self: a #PgiConnection
 * @chat_id: chat id
 * @name: user name as used for messages in this chat
 * @flags: badge in the user list
 * @announce: whether libpurple should write "X entered the room"
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_chat_add_user(PgiConnection *self, int chat_id, const char *name,
                             PgiChatUserFlags flags, gboolean announce, GError **error)
{
    PurpleConvChat *chat;
    PurpleConvChatBuddyFlags purple_flags = PURPLE_CBFLAGS_NONE;

    RESOLVE(self, error, gc);
    chat = find_chat(gc, chat_id, error);
    if (chat == NULL)
        return FALSE;
    if (flags & PGI_CHAT_USER_VOICE) purple_flags |= PURPLE_CBFLAGS_VOICE;
    if (flags & PGI_CHAT_USER_OP) purple_flags |= PURPLE_CBFLAGS_OP;
    purple_conv_chat_add_user(chat, name, NULL, purple_flags, announce);
    return TRUE;
}

/**
 * pgi_connection_chat_remove_user:
 * @self: a #PgiConnection
 * @chat_id: chat id
 * @name: user name
 * @reason: (nullable): why the user left
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_chat_remove_user(PgiConnection *self, int chat_id, const char *name,
                                const char *reason, GError **error)
{
    PurpleConvChat *chat;

    RESOLVE(self, error, gc);
    chat = find_chat(gc, chat_id, error);
    if (chat == NULL)
        return FALSE;
    purple_conv_chat_remove_user(chat, name, reason);
    return TRUE;
}

/**
 * pgi_connection_chat_rename_user:
 * @self: a #PgiConnection
 * @chat_id: chat id
 * @old_name: current user name
 * @new_name: new user name
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_chat_rename_user(PgiConnection *self, int chat_id, const char *old_name,
                                const char *new_name, GError **error)
{
    PurpleConvChat *chat;

    RESOLVE(self, error, gc);
    chat = find_chat(gc, chat_id, error);
    if (chat == NULL)
        return FALSE;
    purple_conv_chat_rename_user(chat, old_name, new_name);
    return TRUE;
}

/* purple_blist_find_chat() only finds anything while the account is connected, which it is not yet when the
 * rooms are listed after the first sync: every chat saved by an earlier session would be added a second time. */
static PurpleChat *
find_blist_chat(PurpleAccount *account, const char *room)
{
    PurpleBlistNode *group, *node;

    for (group = purple_blist_get_root(); group != NULL; group = purple_blist_node_get_sibling_next(group)) {
        for (node = purple_blist_node_get_first_child(group); node != NULL; node = purple_blist_node_get_sibling_next(node)) {
            if (PURPLE_BLIST_NODE_IS_CHAT(node) && purple_chat_get_account((PurpleChat *)node) == account
                && g_strcmp0(g_hash_table_lookup(purple_chat_get_components((PurpleChat *)node), "room"), room) == 0)
                return (PurpleChat *)node;
        }
    }
    return NULL;
}

/**
 * pgi_connection_blist_set_chat:
 * @self: a #PgiConnection
 * @room: room id (the chat's identity)
 * @alias: name shown in the buddy list and as conversation title
 * @group: buddy list group for new entries
 * @error: return location for a #GError
 *
 * Adds the chat to the buddy list or updates its alias.
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_blist_set_chat(PgiConnection *self, const char *room, const char *alias,
                              const char *group, GError **error)
{
    PurpleAccount *account;
    PurpleChat *chat;

    RESOLVE(self, error, gc);
    account = purple_connection_get_account(gc);
    chat = find_blist_chat(account, room);
    if (chat == NULL) {
        GHashTable *components = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
        PurpleGroup *purple_group = purple_find_group(group);

        g_hash_table_insert(components, g_strdup("room"), g_strdup(room));
        chat = purple_chat_new(account, alias, components);
        if (purple_group == NULL) {
            purple_group = purple_group_new(group);
            purple_blist_add_group(purple_group, NULL);
        }
        purple_blist_add_chat(chat, purple_group, NULL);
    } else if (g_strcmp0(purple_chat_get_name(chat), alias) != 0) {
        purple_blist_alias_chat(chat, alias);
    }
    return TRUE;
}

/**
 * pgi_connection_blist_remove_chat:
 * @self: a #PgiConnection
 * @room: room id
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success (also when the chat was not in the list)
 */
gboolean
pgi_connection_blist_remove_chat(PgiConnection *self, const char *room, GError **error)
{
    PurpleChat *chat;

    RESOLVE(self, error, gc);
    chat = find_blist_chat(purple_connection_get_account(gc), room);
    if (chat != NULL)
        purple_blist_remove_chat(chat);
    return TRUE;
}

/**
 * pgi_connection_blist_prune_chats:
 * @self: a #PgiConnection
 * @keep_rooms: (array zero-terminated=1) (element-type utf8): room ids to keep
 * @error: return location for a #GError
 *
 * Removes every buddy list chat of this account whose room is not in @keep_rooms.
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_blist_prune_chats(PgiConnection *self, const char * const *keep_rooms, GError **error)
{
    PurpleAccount *account;
    PurpleBlistNode *group;

    RESOLVE(self, error, gc);
    account = purple_connection_get_account(gc);
    for (group = purple_blist_get_root(); group != NULL; group = purple_blist_node_get_sibling_next(group)) {
        PurpleBlistNode *node, *next;

        if (!PURPLE_BLIST_NODE_IS_GROUP(group))
            continue;
        for (node = purple_blist_node_get_first_child(group); node != NULL; node = next) {
            PurpleChat *chat;
            const char *room;

            next = purple_blist_node_get_sibling_next(node);
            if (!PURPLE_BLIST_NODE_IS_CHAT(node))
                continue;
            chat = (PurpleChat *)node;
            if (purple_chat_get_account(chat) != account)
                continue;
            room = g_hash_table_lookup(purple_chat_get_components(chat), "room");
            if (room == NULL || !g_strv_contains(keep_rooms, room))
                purple_blist_remove_chat(chat);
        }
    }
    return TRUE;
}

/**
 * pgi_connection_blist_set_buddy:
 * @self: a #PgiConnection
 * @who: user name
 * @alias: name the server knows the user by (shown unless the user set their own alias)
 * @group: buddy list group for new entries
 * @error: return location for a #GError
 *
 * Adds the user to the buddy list (without telling the server) or updates the
 * alias. Conversation windows use the alias as the person's name.
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_blist_set_buddy(PgiConnection *self, const char *who, const char *alias,
                               const char *group, GError **error)
{
    PurpleAccount *account;
    PurpleBuddy *buddy;

    RESOLVE(self, error, gc);
    account = purple_connection_get_account(gc);
    buddy = purple_find_buddy(account, who);
    if (buddy == NULL) {
        PurpleGroup *purple_group = purple_find_group(group);

        buddy = purple_buddy_new(account, who, NULL);
        if (purple_group == NULL) {
            purple_group = purple_group_new(group);
            purple_blist_add_group(purple_group, NULL);
        }
        purple_blist_add_buddy(buddy, NULL, purple_group, NULL);
    }
    purple_blist_server_alias_buddy(buddy, alias);
    /* Matrix has no presence a chat client can rely on, so these never look online: keep them visible even
     * for users who hide offline buddies ("Show When Offline" in the buddy list's context menu). */
    purple_blist_node_set_bool((PurpleBlistNode *)buddy, "show_offline", TRUE);
    if (purple_blist_node_get_parent((PurpleBlistNode *)buddy) != NULL)
        purple_blist_node_set_bool(purple_blist_node_get_parent((PurpleBlistNode *)buddy), "show_offline", TRUE);
    return TRUE;
}

/**
 * pgi_connection_blist_prune_buddies:
 * @self: a #PgiConnection
 * @group: only buddies of this group are considered
 * @keep: (array zero-terminated=1) (element-type utf8): user names to keep
 * @error: return location for a #GError
 *
 * Removes buddies of this account in @group that are not in @keep.
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_blist_prune_buddies(PgiConnection *self, const char *group,
                                   const char * const *keep, GError **error)
{
    PurpleAccount *account;
    PurpleGroup *purple_group;
    PurpleBlistNode *contact, *next_contact;

    RESOLVE(self, error, gc);
    account = purple_connection_get_account(gc);
    purple_group = purple_find_group(group);
    if (purple_group == NULL)
        return TRUE;
    for (contact = purple_blist_node_get_first_child((PurpleBlistNode *)purple_group); contact != NULL;
         contact = next_contact) {
        PurpleBlistNode *node, *next;

        next_contact = purple_blist_node_get_sibling_next(contact);
        if (!PURPLE_BLIST_NODE_IS_CONTACT(contact))
            continue;
        for (node = purple_blist_node_get_first_child(contact); node != NULL; node = next) {
            PurpleBuddy *buddy;

            next = purple_blist_node_get_sibling_next(node);
            if (!PURPLE_BLIST_NODE_IS_BUDDY(node))
                continue;
            buddy = (PurpleBuddy *)node;
            if (purple_buddy_get_account(buddy) == account
                && !g_strv_contains(keep, purple_buddy_get_name(buddy)))
                purple_blist_remove_buddy(buddy);
        }
    }
    return TRUE;
}

/**
 * pgi_connection_got_typing:
 * @self: a #PgiConnection
 * @who: the user who is typing in an IM conversation
 * @timeout: seconds after which libpurple clears the notice by itself
 * @state: the typing state
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_got_typing(PgiConnection *self, const char *who, int timeout, PgiTypingState state,
                          GError **error)
{
    RESOLVE(self, error, gc);
    serv_got_typing(gc, who, timeout,
                    state == PGI_TYPING_TYPING ? PURPLE_TYPING
                    : state == PGI_TYPING_TYPED ? PURPLE_TYPED : PURPLE_NOT_TYPING);
    return TRUE;
}

/**
 * pgi_connection_got_typing_stopped:
 * @self: a #PgiConnection
 * @who: the user who stopped typing
 * @error: return location for a #GError
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_got_typing_stopped(PgiConnection *self, const char *who, GError **error)
{
    RESOLVE(self, error, gc);
    serv_got_typing_stopped(gc, who);
    return TRUE;
}
