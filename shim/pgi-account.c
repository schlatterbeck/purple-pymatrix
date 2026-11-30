#include "pgi-private.h"

G_DEFINE_QUARK(pgi-error-quark, pgi_error)

struct _PgiAccount {
    GObject parent_instance;
    char *username;
    char *protocol_id;
};

G_DEFINE_FINAL_TYPE(PgiAccount, pgi_account, G_TYPE_OBJECT)

enum { PROP_USERNAME = 1, PROP_PROTOCOL_ID, N_PROPS };
static GParamSpec *properties[N_PROPS];

static void
pgi_account_set_property(GObject *object, guint id, const GValue *value, GParamSpec *pspec)
{
    PgiAccount *self = PGI_ACCOUNT(object);

    switch (id) {
    case PROP_USERNAME:
        g_free(self->username);
        self->username = g_value_dup_string(value);
        break;
    case PROP_PROTOCOL_ID:
        g_free(self->protocol_id);
        self->protocol_id = g_value_dup_string(value);
        break;
    default:
        G_OBJECT_WARN_INVALID_PROPERTY_ID(object, id, pspec);
    }
}

static void
pgi_account_get_property(GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
    PgiAccount *self = PGI_ACCOUNT(object);

    switch (id) {
    case PROP_USERNAME:
        g_value_set_string(value, self->username);
        break;
    case PROP_PROTOCOL_ID:
        g_value_set_string(value, self->protocol_id);
        break;
    default:
        G_OBJECT_WARN_INVALID_PROPERTY_ID(object, id, pspec);
    }
}

static void
pgi_account_finalize(GObject *object)
{
    PgiAccount *self = PGI_ACCOUNT(object);

    g_free(self->username);
    g_free(self->protocol_id);
    G_OBJECT_CLASS(pgi_account_parent_class)->finalize(object);
}

static void
pgi_account_class_init(PgiAccountClass *klass)
{
    GObjectClass *object_class = G_OBJECT_CLASS(klass);

    object_class->set_property = pgi_account_set_property;
    object_class->get_property = pgi_account_get_property;
    object_class->finalize = pgi_account_finalize;

    properties[PROP_USERNAME] = g_param_spec_string(
        "username", NULL, NULL, NULL,
        G_PARAM_READWRITE | G_PARAM_CONSTRUCT_ONLY | G_PARAM_STATIC_STRINGS);
    properties[PROP_PROTOCOL_ID] = g_param_spec_string(
        "protocol-id", NULL, NULL, NULL,
        G_PARAM_READWRITE | G_PARAM_CONSTRUCT_ONLY | G_PARAM_STATIC_STRINGS);
    g_object_class_install_properties(object_class, N_PROPS, properties);
}

static void
pgi_account_init(PgiAccount *self)
{
}

/**
 * pgi_account_new:
 * @username: the libpurple account name
 * @protocol_id: the libpurple protocol id, e.g. "prpl-pymatrix"
 *
 * Returns: (transfer full): a new #PgiAccount referring to the account by name
 */
PgiAccount *
pgi_account_new(const char *username, const char *protocol_id)
{
    return g_object_new(PGI_TYPE_ACCOUNT, "username", username,
                        "protocol-id", protocol_id, NULL);
}

PgiAccount *
pgi_account_new_from_purple(PurpleAccount *account)
{
    return pgi_account_new(purple_account_get_username(account),
                           purple_account_get_protocol_id(account));
}

PurpleAccount *
pgi_account_resolve(PgiAccount *self, GError **error)
{
    PurpleAccount *account = purple_accounts_find(self->username, self->protocol_id);

    if (account == NULL) {
        g_set_error(error, PGI_ERROR, PGI_ERROR_NO_ACCOUNT,
                    "account %s (%s) no longer exists", self->username, self->protocol_id);
    }
    return account;
}

/**
 * pgi_account_get_username:
 * @self: a #PgiAccount
 *
 * Returns: (transfer none): the account name as given by the user
 */
const char *
pgi_account_get_username(PgiAccount *self)
{
    g_return_val_if_fail(PGI_IS_ACCOUNT(self), NULL);
    return self->username;
}

/**
 * pgi_account_get_protocol_id:
 * @self: a #PgiAccount
 *
 * Returns: (transfer none): the libpurple protocol id
 */
const char *
pgi_account_get_protocol_id(PgiAccount *self)
{
    g_return_val_if_fail(PGI_IS_ACCOUNT(self), NULL);
    return self->protocol_id;
}

/**
 * pgi_account_get_password:
 * @self: a #PgiAccount
 * @error: return location for a #GError
 *
 * Returns: (transfer full) (nullable): the stored password, or %NULL if none
 */
char *
pgi_account_get_password(PgiAccount *self, GError **error)
{
    PurpleAccount *account;

    g_return_val_if_fail(PGI_IS_ACCOUNT(self), NULL);
    account = pgi_account_resolve(self, error);
    return account != NULL ? g_strdup(purple_account_get_password(account)) : NULL;
}

/**
 * pgi_account_get_string:
 * @self: a #PgiAccount
 * @key: setting name
 * @default_value: (nullable): value if the setting is unset
 * @error: return location for a #GError
 *
 * Returns: (transfer full) (nullable): the setting value
 */
char *
pgi_account_get_string(PgiAccount *self, const char *key, const char *default_value,
                       GError **error)
{
    PurpleAccount *account;

    g_return_val_if_fail(PGI_IS_ACCOUNT(self), NULL);
    account = pgi_account_resolve(self, error);
    return account != NULL ? g_strdup(purple_account_get_string(account, key, default_value))
                           : NULL;
}

/**
 * pgi_account_set_string:
 * @self: a #PgiAccount
 * @key: setting name
 * @value: (nullable): new value; %NULL removes the setting
 * @error: return location for a #GError
 *
 * Stores a setting in the account (persisted in libpurple's accounts file).
 * Works for settings that are not shown in the account dialog.
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_account_set_string(PgiAccount *self, const char *key, const char *value, GError **error)
{
    PurpleAccount *account;

    g_return_val_if_fail(PGI_IS_ACCOUNT(self), FALSE);
    account = pgi_account_resolve(self, error);
    if (account == NULL)
        return FALSE;
    if (value != NULL)
        purple_account_set_string(account, key, value);
    else
        purple_account_remove_setting(account, key);
    return TRUE;
}

/**
 * pgi_account_get_int:
 * @self: a #PgiAccount
 * @key: setting name
 * @default_value: value if the setting is unset
 * @error: return location for a #GError
 *
 * Returns: the setting value
 */
int
pgi_account_get_int(PgiAccount *self, const char *key, int default_value, GError **error)
{
    PurpleAccount *account;

    g_return_val_if_fail(PGI_IS_ACCOUNT(self), 0);
    account = pgi_account_resolve(self, error);
    return account != NULL ? purple_account_get_int(account, key, default_value) : 0;
}

/**
 * pgi_account_get_bool:
 * @self: a #PgiAccount
 * @key: setting name
 * @default_value: value if the setting is unset
 * @error: return location for a #GError
 *
 * Returns: the setting value
 */
gboolean
pgi_account_get_bool(PgiAccount *self, const char *key, gboolean default_value, GError **error)
{
    PurpleAccount *account;

    g_return_val_if_fail(PGI_IS_ACCOUNT(self), FALSE);
    account = pgi_account_resolve(self, error);
    return account != NULL ? purple_account_get_bool(account, key, default_value) : FALSE;
}

/**
 * pgi_account_get_connection:
 * @self: a #PgiAccount
 * @error: return location for a #GError (only if the account no longer exists)
 *
 * Returns: (transfer full) (nullable): the active connection, or %NULL if the
 * account is not connected
 */
PgiConnection *
pgi_account_get_connection(PgiAccount *self, GError **error)
{
    PurpleAccount *account;
    PurpleConnection *gc;

    g_return_val_if_fail(PGI_IS_ACCOUNT(self), NULL);
    account = pgi_account_resolve(self, error);
    if (account == NULL)
        return NULL;
    gc = purple_account_get_connection(account);
    return gc != NULL ? pgi_connection_new_from_purple(gc) : NULL;
}
