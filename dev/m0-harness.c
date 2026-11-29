/* Headless libpurple client driving the M0 echo protocol.
 *
 * usage: m0-harness <profile-dir> [cycles]
 *
 * Loads <profile-dir>/plugins/pymatrix.so, checks the account options that the
 * Python side registered, then `cycles` times: connect,
 * send an IM and expect "echo: hello", join a chat and send a chat message
 * and expect "echo: hi", disconnect. Prints "M0 PASS" and exits 0 on success.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <purple.h>

#define UI_ID "m0-harness"
#define PRPL_ID "prpl-pymatrix"

static GMainLoop *loop;
static PurpleAccount *account;
static int cycle, cycles = 1;
static int handle;

static void
fail(const char *why)
{
    fprintf(stderr, "M0 FAIL (cycle %d): %s\n", cycle, why);
    exit(1);
}

static gboolean
watchdog(gpointer data)
{
    fail("timeout");
    return G_SOURCE_REMOVE;
}

/* -- glib event loop for libpurple ---------------------------------------- */
typedef struct {
    PurpleInputFunction function;
    gpointer data;
} IOClosure;

static gboolean
io_invoke(GIOChannel *source, GIOCondition condition, gpointer data)
{
    IOClosure *closure = data;
    PurpleInputCondition cond = 0;

    if (condition & (G_IO_IN | G_IO_HUP | G_IO_ERR)) cond |= PURPLE_INPUT_READ;
    if (condition & (G_IO_OUT | G_IO_ERR)) cond |= PURPLE_INPUT_WRITE;
    closure->function(closure->data, g_io_channel_unix_get_fd(source), cond);
    return TRUE;
}

static guint
loop_input_add(gint fd, PurpleInputCondition condition, PurpleInputFunction function, gpointer data)
{
    IOClosure *closure = g_new0(IOClosure, 1);
    GIOChannel *channel = g_io_channel_unix_new(fd);
    GIOCondition cond = 0;
    guint id;

    closure->function = function;
    closure->data = data;
    if (condition & PURPLE_INPUT_READ) cond |= G_IO_IN | G_IO_HUP | G_IO_ERR;
    if (condition & PURPLE_INPUT_WRITE) cond |= G_IO_OUT | G_IO_ERR;
    id = g_io_add_watch_full(channel, G_PRIORITY_DEFAULT, cond, io_invoke, closure, g_free);
    g_io_channel_unref(channel);
    return id;
}

static gboolean loop_remove(guint id) { return g_source_remove(id); }

static PurpleEventLoopUiOps loop_ops = {
    g_timeout_add, loop_remove, loop_input_add, loop_remove, NULL, g_timeout_add_seconds,
};

static void ui_init(void) { purple_set_blist(purple_blist_new()); purple_blist_load(); }
static PurpleCoreUiOps core_ops = { NULL, NULL, ui_init, NULL, NULL, NULL, NULL, NULL };

/* -- scenario --------------------------------------------------------------- */
static void
on_signed_on(PurpleConnection *gc, gpointer data)
{
    PurpleConversation *conv = purple_conversation_new(PURPLE_CONV_TYPE_IM, account, "bob");

    purple_conv_im_send(PURPLE_CONV_IM(conv), "hello");
}

static void
on_received_im(PurpleAccount *a, char *sender, char *message, PurpleConversation *conv,
               PurpleMessageFlags flags, gpointer data)
{
    GHashTable *components;

    if (strstr(message, "echo: hello") == NULL)
        fail("unexpected IM text");
    components = g_hash_table_new(g_str_hash, g_str_equal);
    g_hash_table_insert(components, "room", "#test:example.org");
    serv_join_chat(purple_account_get_connection(account), components);
    g_hash_table_destroy(components);
}

static void
on_chat_joined(PurpleConversation *conv, gpointer data)
{
    if (strcmp(purple_conversation_get_name(conv), "#test:example.org") != 0)
        fail("unexpected chat name");
    purple_conv_chat_send(PURPLE_CONV_CHAT(conv), "hi");
}

static gboolean
disconnect_idle(gpointer data)
{
    purple_account_disconnect(account);
    return G_SOURCE_REMOVE;
}

static void
on_received_chat(PurpleAccount *a, char *sender, char *message, PurpleConversation *conv,
                 PurpleMessageFlags flags, gpointer data)
{
    if (strstr(message, "echo: hi") == NULL)
        fail("unexpected chat text");
    g_idle_add(disconnect_idle, NULL);
}

static gboolean
connect_idle(gpointer data)
{
    purple_account_connect(account);
    return G_SOURCE_REMOVE;
}

static void
on_signed_off(PurpleConnection *gc, gpointer data)
{
    if (++cycle >= cycles) {
        printf("M0 PASS (%d cycles)\n", cycles);
        g_main_loop_quit(loop);
        return;
    }
    g_idle_add(connect_idle, NULL);
}

static void
on_connection_error(PurpleConnection *gc, PurpleConnectionError err, const gchar *desc, gpointer data)
{
    fprintf(stderr, "connection error %d: %s\n", err, desc);
    fail("connection error");
}

int
main(int argc, char **argv)
{
    PurplePlugin *plugin;
    void *conns, *convs;

    if (argc < 2) {
        fprintf(stderr, "usage: %s <profile-dir> [cycles]\n", argv[0]);
        return 2;
    }
    if (argc > 2) cycles = atoi(argv[2]);

    purple_util_set_user_dir(argv[1]);
    purple_debug_set_enabled(g_getenv("M0_DEBUG") != NULL);
    purple_eventloop_set_ui_ops(&loop_ops);
    purple_core_set_ui_ops(&core_ops);
    if (!purple_core_init(UI_ID))
        fail("purple_core_init");

    {
        char *plugin_dir = g_build_filename(argv[1], "plugins", NULL);

        purple_plugins_add_search_path(plugin_dir);
        g_free(plugin_dir);
    }
    purple_plugins_probe(G_MODULE_SUFFIX);
    plugin = purple_plugins_find_with_id(PRPL_ID);
    if (plugin == NULL)
        fail("protocol plugin not found");
    if (!purple_plugin_is_loaded(plugin) && !purple_plugin_load(plugin))
        fail("protocol plugin failed to load");

    {
        PurplePluginProtocolInfo *info = PURPLE_PLUGIN_PROTOCOL_INFO(plugin);
        GList *options = info->protocol_options;

        if (g_list_length(options) != 2
            || strcmp(purple_account_option_get_setting(options->data), "homeserver") != 0
            || strcmp(purple_account_option_get_setting(options->next->data), "device_name") != 0)
            fail("account options not registered by the Python side");
    }

    account = purple_account_new("@tester:example.org", PRPL_ID);
    purple_account_set_password(account, "secret");
    purple_account_set_string(account, "homeserver", "https://example.org");
    purple_accounts_add(account);
    purple_account_set_enabled(account, UI_ID, TRUE);

    conns = purple_connections_get_handle();
    convs = purple_conversations_get_handle();
    purple_signal_connect(conns, "signed-on", &handle, PURPLE_CALLBACK(on_signed_on), NULL);
    purple_signal_connect(conns, "signed-off", &handle, PURPLE_CALLBACK(on_signed_off), NULL);
    purple_signal_connect(conns, "connection-error", &handle, PURPLE_CALLBACK(on_connection_error), NULL);
    purple_signal_connect(convs, "received-im-msg", &handle, PURPLE_CALLBACK(on_received_im), NULL);
    purple_signal_connect(convs, "chat-joined", &handle, PURPLE_CALLBACK(on_chat_joined), NULL);
    purple_signal_connect(convs, "received-chat-msg", &handle, PURPLE_CALLBACK(on_received_chat), NULL);

    g_timeout_add_seconds(60, watchdog, NULL);
    g_idle_add(connect_idle, NULL);
    loop = g_main_loop_new(NULL, FALSE);
    g_main_loop_run(loop);

    /* Unloading must not crash either. */
    if (!purple_plugin_unload(plugin))
        fail("plugin unload");
    purple_core_quit();
    return 0;
}
