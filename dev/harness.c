/* Headless libpurple 2 client that drives the installed plugin.
 *
 * usage: harness <profile-dir> <homeserver-url> <matrix-id> <password> <scenario>
 *
 * scenarios:
 *   login        connect, expect a saved session in the account settings, disconnect
 *   reconnect    like login, then connect again WITHOUT a password and expect the
 *                saved session to be used (same device id)
 *   error <n>    expect the connection to fail with libpurple error reason <n>
 *
 * The last line on stdout is "OK ..." (exit 0) or "FAIL ..." (exit 1).
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <purple.h>

#define UI_ID "harness"
#define PRPL_ID "prpl-pymatrix"

typedef enum { LOGIN, RECONNECT, ERROR } Scenario;

static GMainLoop *loop;
static PurpleAccount *account;
static Scenario scenario;
static int expected_reason;
static int connects;
static char *first_device;
static int handle;

static void
finish(gboolean ok, const char *fmt, ...) G_GNUC_PRINTF(2, 3);

static void
finish(gboolean ok, const char *fmt, ...)
{
    static gboolean finished;
    va_list args;

    if (finished)
        return; /* the first verdict counts; libpurple keeps signalling while it tears down */
    finished = TRUE;
    printf("%s ", ok ? "OK" : "FAIL");
    va_start(args, fmt);
    vprintf(fmt, args);
    va_end(args);
    printf("\n");
    fflush(stdout);
    if (!ok)
        exit(1);
    g_main_loop_quit(loop);
}

static gboolean
watchdog(gpointer data)
{
    finish(FALSE, "timeout");
    return G_SOURCE_REMOVE;
}

/* -- glib event loop for libpurple ----------------------------------------- */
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
    g_timeout_add, loop_remove, loop_input_add, loop_remove, NULL, g_timeout_add_seconds, NULL, NULL,
};

static void ui_init(void) { purple_set_blist(purple_blist_new()); purple_blist_load(); }
static PurpleCoreUiOps core_ops = { NULL, NULL, ui_init, NULL, NULL, NULL, NULL, NULL };

/* -- scenarios ----------------------------------------------------------------- */
static gboolean
connect_idle(gpointer data)
{
    purple_account_connect(account);
    return G_SOURCE_REMOVE;
}

static gboolean
disconnect_idle(gpointer data)
{
    purple_account_disconnect(account);
    return G_SOURCE_REMOVE;
}

static void
on_signed_on(PurpleConnection *gc, gpointer data)
{
    const char *token = purple_account_get_string(account, "matrix_access_token", NULL);
    const char *device = purple_account_get_string(account, "matrix_device_id", NULL);

    if (scenario == ERROR) {
        finish(FALSE, "signed on but an error was expected");
        return;
    }
    if (token == NULL || *token == '\0' || device == NULL || *device == '\0') {
        finish(FALSE, "signed on but no saved session in the account settings");
        return;
    }
    connects++;
    if (first_device == NULL)
        first_device = g_strdup(device);
    else if (strcmp(first_device, device) != 0) {
        finish(FALSE, "device changed from %s to %s", first_device, device);
        return;
    }
    g_idle_add(disconnect_idle, NULL);
}

static void
on_signed_off(PurpleConnection *gc, gpointer data)
{
    if (scenario == RECONNECT && connects == 1) {
        purple_account_set_password(account, NULL); /* the saved session must be enough */
        g_idle_add(connect_idle, NULL);
        return;
    }
    finish(TRUE, "device=%s connects=%d", first_device, connects);
}

static void
on_connection_error(PurpleConnection *gc, PurpleConnectionError reason, const gchar *description, gpointer data)
{
    if (scenario == ERROR && (int)reason == expected_reason)
        finish(TRUE, "reason=%d description=%s", (int)reason, description);
    else
        finish(FALSE, "connection error %d: %s", (int)reason, description);
}

int
main(int argc, char **argv)
{
    PurplePlugin *plugin;
    char *plugin_dir;
    void *conns;

    if (argc < 6) {
        fprintf(stderr, "usage: %s <profile> <homeserver-url> <matrix-id> <password> login|reconnect|error <n>\n", argv[0]);
        return 2;
    }
    if (strcmp(argv[5], "login") == 0) scenario = LOGIN;
    else if (strcmp(argv[5], "reconnect") == 0) scenario = RECONNECT;
    else if (strcmp(argv[5], "error") == 0 && argc > 6) { scenario = ERROR; expected_reason = atoi(argv[6]); }
    else { fprintf(stderr, "unknown scenario\n"); return 2; }

    purple_util_set_user_dir(argv[1]);
    purple_debug_set_enabled(g_getenv("HARNESS_DEBUG") != NULL);
    purple_eventloop_set_ui_ops(&loop_ops);
    purple_core_set_ui_ops(&core_ops);
    if (!purple_core_init(UI_ID))
        finish(FALSE, "purple_core_init");

    plugin_dir = g_build_filename(argv[1], "plugins", NULL);
    purple_plugins_add_search_path(plugin_dir);
    g_free(plugin_dir);
    purple_plugins_probe(G_MODULE_SUFFIX);
    plugin = purple_plugins_find_with_id(PRPL_ID);
    if (plugin == NULL)
        finish(FALSE, "protocol plugin not found");
    if (!purple_plugin_is_loaded(plugin) && !purple_plugin_load(plugin))
        finish(FALSE, "protocol plugin failed to load");

    {
        PurplePluginProtocolInfo *info = PURPLE_PLUGIN_PROTOCOL_INFO(plugin);
        GList *options = info->protocol_options;

        if (g_list_length(options) != 2
            || strcmp(purple_account_option_get_setting(options->data), "homeserver") != 0
            || strcmp(purple_account_option_get_setting(options->next->data), "device_name") != 0)
            finish(FALSE, "account options not registered by the Python side");
    }

    account = purple_account_new(argv[3], PRPL_ID);
    purple_account_set_password(account, argv[4]);
    purple_account_set_string(account, "homeserver", argv[2]);
    purple_accounts_add(account);
    purple_account_set_enabled(account, UI_ID, TRUE);

    conns = purple_connections_get_handle();
    purple_signal_connect(conns, "signed-on", &handle, PURPLE_CALLBACK(on_signed_on), NULL);
    purple_signal_connect(conns, "signed-off", &handle, PURPLE_CALLBACK(on_signed_off), NULL);
    purple_signal_connect(conns, "connection-error", &handle, PURPLE_CALLBACK(on_connection_error), NULL);

    g_timeout_add_seconds(45, watchdog, NULL);
    g_idle_add(connect_idle, NULL);
    loop = g_main_loop_new(NULL, FALSE);
    g_main_loop_run(loop);

    if (!purple_plugin_unload(plugin))
        finish(FALSE, "plugin unload");
    purple_core_quit();
    return 0;
}
