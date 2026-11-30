/* The PurplePluginProtocolInfo table. Every callback only converts libpurple
 * arguments to Pgi wrappers and dispatches to the Python implementation. */
#include "pgi-private.h"

#define PGI_DEBUG_CATEGORY "pgi"

static PurplePluginProtocolInfo prpl_info;
static GPtrArray *actions; /* alternating name, label (owned) */

#define CLASS_OF(proto) PGI_PROTOCOL_GET_CLASS(proto)

static const char *
prpl_list_icon(PurpleAccount *account, PurpleBuddy *buddy)
{
    return "matrix";
}

static GList *
prpl_status_types(PurpleAccount *account)
{
    GList *types = NULL;

    types = g_list_append(types, purple_status_type_new(PURPLE_STATUS_AVAILABLE, "available", NULL, TRUE));
    types = g_list_append(types, purple_status_type_new(PURPLE_STATUS_OFFLINE, "offline", NULL, TRUE));
    return types;
}

static GList *
prpl_chat_info(PurpleConnection *gc)
{
    struct proto_chat_entry *entry = g_new0(struct proto_chat_entry, 1);

    entry->label = "_Room (alias or ID):";
    entry->identifier = "room";
    entry->required = TRUE;
    return g_list_append(NULL, entry);
}

static GHashTable *
prpl_chat_info_defaults(PurpleConnection *gc, const char *chat_name)
{
    GHashTable *defaults = g_hash_table_new_full(g_str_hash, g_str_equal, NULL, g_free);

    if (chat_name != NULL)
        g_hash_table_insert(defaults, "room", g_strdup(chat_name));
    return defaults;
}

static char *
prpl_get_chat_name(GHashTable *components)
{
    return g_strdup(g_hash_table_lookup(components, "room"));
}

static void
no_protocol(PurpleConnection *gc, const char *what)
{
    purple_debug_error(PGI_DEBUG_CATEGORY, "%s: no protocol implementation registered\n", what);
    if (gc != NULL) {
        purple_connection_error_reason(gc, PURPLE_CONNECTION_ERROR_OTHER_ERROR,
                                       "The Python protocol implementation is not loaded.");
    }
}

static void
prpl_login(PurpleAccount *account)
{
    PurpleConnection *gc = purple_account_get_connection(account);
    g_autoptr(PgiProtocol) protocol = pgi_protocol_get_instance() != NULL
        ? g_object_ref(pgi_protocol_get_instance()) : NULL;
    g_autoptr(PgiAccount) wrapper = NULL;

    pgi_protocol_connect_signals();
    if (protocol == NULL || CLASS_OF(protocol)->login == NULL) {
        no_protocol(gc, "login");
        return;
    }
    wrapper = pgi_account_new_from_purple(account);
    CLASS_OF(protocol)->login(protocol, wrapper);
}

static void
prpl_close(PurpleConnection *gc)
{
    g_autoptr(PgiProtocol) protocol = pgi_protocol_get_instance() != NULL
        ? g_object_ref(pgi_protocol_get_instance()) : NULL;
    g_autoptr(PgiConnection) wrapper = NULL;

    pgi_requests_drop(gc);
    if (protocol == NULL || CLASS_OF(protocol)->close == NULL)
        return;
    wrapper = pgi_connection_new_from_purple(gc);
    CLASS_OF(protocol)->close(protocol, wrapper);
}

static int
prpl_send_im(PurpleConnection *gc, const char *who, const char *message, PurpleMessageFlags flags)
{
    g_autoptr(PgiProtocol) protocol = pgi_protocol_get_instance() != NULL
        ? g_object_ref(pgi_protocol_get_instance()) : NULL;
    g_autoptr(PgiConnection) wrapper = NULL;

    if (protocol == NULL || CLASS_OF(protocol)->send_im == NULL)
        return -ENOSYS;
    wrapper = pgi_connection_new_from_purple(gc);
    return CLASS_OF(protocol)->send_im(protocol, wrapper, who, message, PGI_MESSAGE_NONE);
}

static void
prpl_join_chat(PurpleConnection *gc, GHashTable *components)
{
    g_autoptr(PgiProtocol) protocol = pgi_protocol_get_instance() != NULL
        ? g_object_ref(pgi_protocol_get_instance()) : NULL;
    g_autoptr(PgiConnection) wrapper = NULL;
    const char *room = g_hash_table_lookup(components, "room");

    if (protocol == NULL || CLASS_OF(protocol)->join_chat == NULL || room == NULL) {
        purple_serv_got_join_chat_failed(gc, components);
        return;
    }
    wrapper = pgi_connection_new_from_purple(gc);
    CLASS_OF(protocol)->join_chat(protocol, wrapper, room);
}

static void
prpl_reject_chat(PurpleConnection *gc, GHashTable *components)
{
    g_autoptr(PgiProtocol) protocol = pgi_protocol_get_instance() != NULL
        ? g_object_ref(pgi_protocol_get_instance()) : NULL;
    g_autoptr(PgiConnection) wrapper = NULL;
    const char *room = g_hash_table_lookup(components, "room");

    if (protocol == NULL || CLASS_OF(protocol)->reject_chat == NULL || room == NULL)
        return;
    wrapper = pgi_connection_new_from_purple(gc);
    CLASS_OF(protocol)->reject_chat(protocol, wrapper, room);
}

/* Buddy list context menu: "Leave" for the rooms and direct conversations of this protocol. */
static void
prpl_node_leave(PurpleBlistNode *node, gpointer data)
{
    g_autoptr(PgiProtocol) protocol = pgi_protocol_get_instance() != NULL
        ? g_object_ref(pgi_protocol_get_instance()) : NULL;
    g_autoptr(PgiConnection) wrapper = NULL;
    PurpleAccount *account;
    PurpleConnection *gc;
    gboolean is_chat = PURPLE_BLIST_NODE_IS_CHAT(node);
    const char *name;

    if (protocol == NULL || CLASS_OF(protocol)->node_action == NULL)
        return;
    if (is_chat) {
        PurpleChat *chat = (PurpleChat *)node;

        account = purple_chat_get_account(chat);
        name = g_hash_table_lookup(purple_chat_get_components(chat), "room");
    } else if (PURPLE_BLIST_NODE_IS_BUDDY(node)) {
        account = purple_buddy_get_account((PurpleBuddy *)node);
        name = purple_buddy_get_name((PurpleBuddy *)node);
    } else {
        return;
    }
    gc = account != NULL ? purple_account_get_connection(account) : NULL;
    if (gc == NULL || name == NULL)
        return;
    wrapper = pgi_connection_new_from_purple(gc);
    CLASS_OF(protocol)->node_action(protocol, wrapper, "leave", is_chat, name);
}

static GList *
prpl_blist_node_menu(PurpleBlistNode *node)
{
    const char *label = PURPLE_BLIST_NODE_IS_CHAT(node) ? "Leave Room"
        : PURPLE_BLIST_NODE_IS_BUDDY(node) ? "Leave Conversation" : NULL;

    if (label == NULL)
        return NULL;
    return g_list_append(NULL, purple_menu_action_new(label, PURPLE_CALLBACK(prpl_node_leave), NULL, NULL));
}

static void
prpl_chat_leave(PurpleConnection *gc, int id)
{
    g_autoptr(PgiProtocol) protocol = pgi_protocol_get_instance() != NULL
        ? g_object_ref(pgi_protocol_get_instance()) : NULL;
    g_autoptr(PgiConnection) wrapper = NULL;

    if (protocol == NULL || CLASS_OF(protocol)->chat_leave == NULL)
        return;
    wrapper = pgi_connection_new_from_purple(gc);
    CLASS_OF(protocol)->chat_leave(protocol, wrapper, id);
}

static int
prpl_chat_send(PurpleConnection *gc, int id, const char *message, PurpleMessageFlags flags)
{
    g_autoptr(PgiProtocol) protocol = pgi_protocol_get_instance() != NULL
        ? g_object_ref(pgi_protocol_get_instance()) : NULL;
    g_autoptr(PgiConnection) wrapper = NULL;

    if (protocol == NULL || CLASS_OF(protocol)->chat_send == NULL)
        return -ENOSYS;
    wrapper = pgi_connection_new_from_purple(gc);
    return CLASS_OF(protocol)->chat_send(protocol, wrapper, id, message, PGI_MESSAGE_NONE);
}

static unsigned int
prpl_send_typing(PurpleConnection *gc, const char *name, PurpleTypingState state)
{
    g_autoptr(PgiProtocol) protocol = pgi_protocol_get_instance() != NULL
        ? g_object_ref(pgi_protocol_get_instance()) : NULL;
    g_autoptr(PgiConnection) wrapper = NULL;
    PgiTypingState pgi_state = state == PURPLE_TYPING ? PGI_TYPING_TYPING
        : state == PURPLE_TYPED ? PGI_TYPING_TYPED : PGI_TYPING_NONE;

    if (protocol == NULL || CLASS_OF(protocol)->send_typing == NULL)
        return 0;
    wrapper = pgi_connection_new_from_purple(gc);
    return CLASS_OF(protocol)->send_typing(protocol, wrapper, name, pgi_state);
}

static void
prpl_set_chat_topic(PurpleConnection *gc, int id, const char *topic)
{
    g_autoptr(PgiProtocol) protocol = pgi_protocol_get_instance() != NULL
        ? g_object_ref(pgi_protocol_get_instance()) : NULL;
    g_autoptr(PgiConnection) wrapper = NULL;

    if (protocol == NULL || CLASS_OF(protocol)->set_chat_topic == NULL)
        return;
    wrapper = pgi_connection_new_from_purple(gc);
    CLASS_OF(protocol)->set_chat_topic(protocol, wrapper, id, topic);
}

PurplePluginProtocolInfo *
pgi_prpl_get_info(void)
{
    if (prpl_info.struct_size == 0) {
        prpl_info.options = OPT_PROTO_PASSWORD_OPTIONAL | OPT_PROTO_CHAT_TOPIC;
        prpl_info.list_icon = prpl_list_icon;
        prpl_info.status_types = prpl_status_types;
        prpl_info.chat_info = prpl_chat_info;
        prpl_info.chat_info_defaults = prpl_chat_info_defaults;
        prpl_info.get_chat_name = prpl_get_chat_name;
        prpl_info.login = prpl_login;
        prpl_info.close = prpl_close;
        prpl_info.send_im = prpl_send_im;
        prpl_info.join_chat = prpl_join_chat;
        prpl_info.chat_leave = prpl_chat_leave;
        prpl_info.reject_chat = prpl_reject_chat;
        prpl_info.blist_node_menu = prpl_blist_node_menu;
        prpl_info.chat_send = prpl_chat_send;
        prpl_info.send_typing = prpl_send_typing;
        prpl_info.set_chat_topic = prpl_set_chat_topic;
        prpl_info.struct_size = sizeof(PurplePluginProtocolInfo);
    }
    return &prpl_info;
}

static void
prpl_action_activated(PurplePluginAction *action)
{
    PurpleConnection *gc = action->context;
    g_autoptr(PgiProtocol) protocol = pgi_protocol_get_instance() != NULL
        ? g_object_ref(pgi_protocol_get_instance()) : NULL;
    g_autoptr(PgiConnection) wrapper = NULL;

    if (protocol == NULL || CLASS_OF(protocol)->activate_action == NULL || gc == NULL)
        return;
    wrapper = pgi_connection_new_from_purple(gc);
    CLASS_OF(protocol)->activate_action(protocol, wrapper, action->user_data);
}

GList *
pgi_prpl_actions(PurplePlugin *plugin, gpointer context)
{
    GList *list = NULL;
    guint i;

    for (i = 0; actions != NULL && i + 1 < actions->len; i += 2) {
        PurplePluginAction *action = purple_plugin_action_new(g_ptr_array_index(actions, i + 1),
                                                              prpl_action_activated);

        action->user_data = g_ptr_array_index(actions, i);
        list = g_list_append(list, action);
    }
    return list;
}

/**
 * pgi_add_action:
 * @name: identifier passed to the protocol's activate_action
 * @label: text of the menu entry (in the Accounts menu, under the account)
 *
 * Adds an entry to the account's action menu. Call while the plugin loads.
 */
void
pgi_add_action(const char *name, const char *label)
{
    if (actions == NULL)
        actions = g_ptr_array_new_with_free_func(g_free);
    g_ptr_array_add(actions, g_strdup(name));
    g_ptr_array_add(actions, g_strdup(label));
}

void
pgi_prpl_reset(void)
{
    pgi_requests_drop_all();
    g_clear_pointer(&actions, g_ptr_array_unref);
    g_list_free_full(prpl_info.protocol_options, (GDestroyNotify)purple_account_option_destroy);
    prpl_info.protocol_options = NULL;
}

/**
 * pgi_add_account_option_string:
 * @label: text shown in the account dialog
 * @key: setting name, read back with pgi_account_get_string()
 * @default_value: (nullable): default value
 *
 * Adds a text field to the account dialog. Call before the account dialog is
 * used, i.e. while the plugin loads.
 */
void
pgi_add_account_option_string(const char *label, const char *key, const char *default_value)
{
    prpl_info.protocol_options = g_list_append(
        prpl_info.protocol_options, purple_account_option_string_new(label, key, default_value));
}

/**
 * pgi_add_account_option_bool:
 * @label: text shown in the account dialog
 * @key: setting name, read back with pgi_account_get_bool()
 * @default_value: default value
 *
 * Adds a checkbox to the account dialog. See pgi_add_account_option_string().
 */
void
pgi_add_account_option_bool(const char *label, const char *key, gboolean default_value)
{
    prpl_info.protocol_options = g_list_append(
        prpl_info.protocol_options, purple_account_option_bool_new(label, key, default_value));
}

/**
 * pgi_add_account_option_int:
 * @label: text shown in the account dialog
 * @key: setting name, read back with pgi_account_get_int()
 * @default_value: default value
 *
 * Adds a number field to the account dialog. See pgi_add_account_option_string().
 */
void
pgi_add_account_option_int(const char *label, const char *key, int default_value)
{
    prpl_info.protocol_options = g_list_append(
        prpl_info.protocol_options, purple_account_option_int_new(label, key, default_value));
}
