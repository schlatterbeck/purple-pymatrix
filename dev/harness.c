/* Headless libpurple 2 client that drives the installed plugin.
 *
 * usage: harness <profile-dir> <homeserver-url> <matrix-id> <password> <scenario>
 *
 * scenarios:
 *   login        connect, expect a saved session in the account settings, disconnect
 *   reconnect    like login, then connect again WITHOUT a password and expect the
 *                saved session to be used (same device id)
 *   error <n>    expect the connection to fail with libpurple error reason <n>
 *   listen       stay connected and print what libpurple shows (tab separated lines):
 *                  READY | BLIST <name> <alias> | CHAT/IM <title> <who> <flags-hex> <text> |
 *                  JOINED <title> | JOINFAILED <room> | INFO <title> <topic> <users>
 *                commands on stdin: "join <room>", "info <room>", "blist", "quit",
 *                  "send <user> <html>" (IM), "chat <room> <html>", "typing <user> <0|1|2>",
 *                  "topic <room> <text>", "seen <room-or-user>", "unseen <room-or-user> <n>"
 *                  ("seen"/"unseen" imitate Pidgin updating its unseen-message count)
 *                more output: TYPING <user> | TYPINGSTOP <user>
 *
 * The last line on stdout is "OK ..." (exit 0) or "FAIL ..." (exit 1).
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <purple.h>

#define UI_ID "harness"
#define PRPL_ID "prpl-pymatrix"

typedef enum { LOGIN, RECONNECT, ERROR, LISTEN } Scenario;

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


/* -- listen scenario --------------------------------------------------------------- */
static void
say(const char *kind, const char *a, const char *b, const char *c, const char *d)
{
    printf("%s\t%s\t%s\t%s\t%s\n", kind, a ? a : "", b ? b : "", c ? c : "", d ? d : "");
    fflush(stdout);
}

static void
print_blist(void)
{
    PurpleBlistNode *group, *node;

    for (group = purple_blist_get_root(); group != NULL; group = purple_blist_node_get_sibling_next(group)) {
        if (!PURPLE_BLIST_NODE_IS_GROUP(group))
            continue;
        for (node = purple_blist_node_get_first_child(group); node != NULL; node = purple_blist_node_get_sibling_next(node)) {
            if (PURPLE_BLIST_NODE_IS_CHAT(node) && purple_chat_get_account((PurpleChat *)node) == account) {
                PurpleChat *chat = (PurpleChat *)node;

                say("BLIST", "chat", g_hash_table_lookup(purple_chat_get_components(chat), "room"), purple_chat_get_name(chat), NULL);
            } else if (PURPLE_BLIST_NODE_IS_CONTACT(node)) {
                PurpleBlistNode *child;

                for (child = purple_blist_node_get_first_child(node); child != NULL; child = purple_blist_node_get_sibling_next(child)) {
                    PurpleBuddy *buddy = (PurpleBuddy *)child;

                    if (PURPLE_BLIST_NODE_IS_BUDDY(child) && purple_buddy_get_account(buddy) == account)
                        say("BLIST", "buddy", purple_buddy_get_name(buddy), purple_buddy_get_alias(buddy), NULL);
                }
            }
        }
    }
}

static void
on_wrote_msg(PurpleAccount *a, const char *who, char *message, PurpleConversation *conv,
             PurpleMessageFlags flags, gpointer data)
{
    char flag_text[16];

    if (scenario != LISTEN)
        return;
    g_snprintf(flag_text, sizeof flag_text, "%x", (unsigned)flags);
    say(purple_conversation_get_type(conv) == PURPLE_CONV_TYPE_CHAT ? "CHAT" : "IM",
        purple_conversation_get_title(conv), who, flag_text, message);
}

static void
on_chat_joined(PurpleConversation *conv, gpointer data)
{
    say("JOINED", purple_conversation_get_title(conv), purple_conversation_get_name(conv), NULL, NULL);
}

static void
on_chat_join_failed(PurpleConnection *gc, GHashTable *components, gpointer data)
{
    say("JOINFAILED", g_hash_table_lookup(components, "room"), NULL, NULL, NULL);
}

static void
on_buddy_typing(PurpleAccount *a, const char *name, gpointer data)
{
    say("TYPING", name, NULL, NULL, NULL);
}

static void
on_buddy_typing_stopped(PurpleAccount *a, const char *name, gpointer data)
{
    say("TYPINGSTOP", name, NULL, NULL, NULL);
}

/* A conversation by the name libpurple knows it under: a chat (room id) or an IM (user). */
static PurpleConversation *
find_any(const char *name)
{
    PurpleConversation *conv = purple_find_conversation_with_account(PURPLE_CONV_TYPE_CHAT, name, account);

    return conv != NULL ? conv : purple_find_conversation_with_account(PURPLE_CONV_TYPE_IM, name, account);
}

static void
do_command(char *cmd)
{
    char **words = g_strsplit(cmd, " ", 3); /* command, target, rest */
    PurpleConnection *gc = purple_account_get_connection(account);

    if (words[0] != NULL && words[1] != NULL && strcmp(words[0], "send") == 0 && words[2] != NULL) {
        PurpleConversation *conv = purple_find_conversation_with_account(PURPLE_CONV_TYPE_IM, words[1], account);

        if (conv == NULL)
            conv = purple_conversation_new(PURPLE_CONV_TYPE_IM, account, words[1]);
        purple_conv_im_send(PURPLE_CONV_IM(conv), words[2]);
    } else if (words[0] != NULL && words[1] != NULL && strcmp(words[0], "chat") == 0 && words[2] != NULL) {
        PurpleConversation *conv = purple_find_conversation_with_account(PURPLE_CONV_TYPE_CHAT, words[1], account);

        if (conv != NULL)
            purple_conv_chat_send(PURPLE_CONV_CHAT(conv), words[2]);
        else
            say("ERROR", "no such chat", words[1], NULL, NULL);
    } else if (words[0] != NULL && words[1] != NULL && strcmp(words[0], "typing") == 0 && words[2] != NULL) {
        serv_send_typing(gc, words[1], (PurpleTypingState)atoi(words[2]));
    } else if (words[0] != NULL && words[1] != NULL && strcmp(words[0], "topic") == 0 && words[2] != NULL) {
        PurpleConversation *conv = purple_find_conversation_with_account(PURPLE_CONV_TYPE_CHAT, words[1], account);
        PurplePlugin *prpl = purple_find_prpl(PRPL_ID);

        if (conv != NULL && PURPLE_PLUGIN_PROTOCOL_INFO(prpl)->set_chat_topic != NULL)
            PURPLE_PLUGIN_PROTOCOL_INFO(prpl)->set_chat_topic(gc, purple_conv_chat_get_id(PURPLE_CONV_CHAT(conv)), words[2]);
    } else if (words[0] != NULL && words[1] != NULL && (strcmp(words[0], "seen") == 0 || strcmp(words[0], "unseen") == 0)) {
        PurpleConversation *conv = find_any(words[1]);

        if (conv != NULL) {
            int count = strcmp(words[0], "seen") == 0 ? 0 : (words[2] != NULL ? atoi(words[2]) : 1);

            purple_conversation_set_data(conv, "unseen-count", GINT_TO_POINTER(count));
            purple_conversation_update(conv, PURPLE_CONV_UPDATE_UNSEEN);
        }
    }
    g_strfreev(words);
}

static gboolean
on_stdin(GIOChannel *source, GIOCondition condition, gpointer data)
{
    char *line = NULL;
    GIOStatus status = g_io_channel_read_line(source, &line, NULL, NULL, NULL);

    if (status == G_IO_STATUS_EOF || status == G_IO_STATUS_ERROR) {
        g_main_loop_quit(loop);
        return G_SOURCE_REMOVE;
    }
    if (line != NULL) {
        char *cmd = g_strstrip(line);

        if (g_str_has_prefix(cmd, "join ")) {
            GHashTable *components = g_hash_table_new(g_str_hash, g_str_equal);

            g_hash_table_insert(components, "room", cmd + 5);
            serv_join_chat(purple_account_get_connection(account), components);
            g_hash_table_destroy(components);
        } else if (g_str_has_prefix(cmd, "info ")) {
            PurpleConversation *conv = purple_find_conversation_with_account(PURPLE_CONV_TYPE_CHAT, cmd + 5, account);

            if (conv == NULL) {
                say("INFO", cmd + 5, "no such conversation", NULL, NULL);
            } else {
                GString *users = g_string_new(NULL);
                GList *l;

                for (l = purple_conv_chat_get_users(PURPLE_CONV_CHAT(conv)); l != NULL; l = l->next)
                    g_string_append_printf(users, "%s%s", users->len ? "," : "", ((PurpleConvChatBuddy *)l->data)->name);
                say("INFO", purple_conversation_get_title(conv), purple_conv_chat_get_topic(PURPLE_CONV_CHAT(conv)), users->str, NULL);
                g_string_free(users, TRUE);
            }
        } else if (strcmp(cmd, "blist") == 0) {
            print_blist();
        } else if (strcmp(cmd, "quit") == 0) {
            g_main_loop_quit(loop);
        } else {
            do_command(cmd);
        }
        g_free(line);
    }
    return G_SOURCE_CONTINUE;
}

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
    if (scenario == LISTEN) {
        print_blist();
        say("READY", NULL, NULL, NULL, NULL);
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
    if (scenario == LISTEN) {
        finish(TRUE, "disconnected");
        return;
    }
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
        fprintf(stderr, "usage: %s <profile> <homeserver-url> <matrix-id> <password> login|reconnect|error <n>|listen\n", argv[0]);
        return 2;
    }
    if (strcmp(argv[5], "login") == 0) scenario = LOGIN;
    else if (strcmp(argv[5], "reconnect") == 0) scenario = RECONNECT;
    else if (strcmp(argv[5], "listen") == 0) scenario = LISTEN;
    else if (strcmp(argv[5], "error") == 0 && argc > 6) { scenario = ERROR; expected_reason = atoi(argv[6]); }
    else { fprintf(stderr, "unknown scenario\n"); return 2; }

    purple_util_set_user_dir(argv[1]);
    purple_debug_set_enabled(g_getenv("HARNESS_DEBUG") != NULL);
    purple_eventloop_set_ui_ops(&loop_ops);
    purple_core_set_ui_ops(&core_ops);
    /* Our plugin must be known before libpurple restores the saved accounts. */
    plugin_dir = g_build_filename(argv[1], "plugins", NULL);
    purple_plugins_add_search_path(plugin_dir);
    g_free(plugin_dir);
    if (!purple_core_init(UI_ID))
        finish(FALSE, "purple_core_init");
    plugin = purple_plugins_find_with_id(PRPL_ID);
    if (plugin == NULL)
        finish(FALSE, "protocol plugin not found");
    if (!purple_plugin_is_loaded(plugin) && !purple_plugin_load(plugin))
        finish(FALSE, "protocol plugin failed to load");

    {
        PurplePluginProtocolInfo *info = PURPLE_PLUGIN_PROTOCOL_INFO(plugin);
        GList *options = info->protocol_options;

        if (g_list_length(options) != 3
            || strcmp(purple_account_option_get_setting(options->data), "homeserver") != 0
            || strcmp(purple_account_option_get_setting(options->next->data), "device_name") != 0
            || strcmp(purple_account_option_get_setting(options->next->next->data), "show_reactions") != 0)
            finish(FALSE, "account options not registered by the Python side");
    }

    account = purple_accounts_find(argv[3], PRPL_ID); /* restored from an earlier run in this profile */
    if (account == NULL) {
        account = purple_account_new(argv[3], PRPL_ID);
        purple_accounts_add(account);
    }
    purple_account_set_password(account, argv[4]);
    purple_account_set_string(account, "homeserver", argv[2]);
    purple_account_set_enabled(account, UI_ID, TRUE);

    conns = purple_connections_get_handle();
    purple_signal_connect(conns, "signed-on", &handle, PURPLE_CALLBACK(on_signed_on), NULL);
    purple_signal_connect(conns, "signed-off", &handle, PURPLE_CALLBACK(on_signed_off), NULL);
    purple_signal_connect(conns, "connection-error", &handle, PURPLE_CALLBACK(on_connection_error), NULL);
    {
        void *convs = purple_conversations_get_handle();

        purple_signal_connect(convs, "wrote-chat-msg", &handle, PURPLE_CALLBACK(on_wrote_msg), NULL);
        purple_signal_connect(convs, "wrote-im-msg", &handle, PURPLE_CALLBACK(on_wrote_msg), NULL);
        purple_signal_connect(convs, "chat-joined", &handle, PURPLE_CALLBACK(on_chat_joined), NULL);
        purple_signal_connect(convs, "chat-join-failed", &handle, PURPLE_CALLBACK(on_chat_join_failed), NULL);
        purple_signal_connect(convs, "buddy-typing", &handle, PURPLE_CALLBACK(on_buddy_typing), NULL);
        purple_signal_connect(convs, "buddy-typing-stopped", &handle, PURPLE_CALLBACK(on_buddy_typing_stopped), NULL);
    }

    if (scenario == LISTEN) {
        GIOChannel *input = g_io_channel_unix_new(0);

        g_io_add_watch(input, G_IO_IN | G_IO_HUP, on_stdin, NULL);
        g_timeout_add_seconds(120, watchdog, NULL);
    } else {
        g_timeout_add_seconds(45, watchdog, NULL);
    }
    g_idle_add(connect_idle, NULL);
    loop = g_main_loop_new(NULL, FALSE);
    g_main_loop_run(loop);

    if (scenario == LISTEN && purple_account_is_connected(account)) {
        purple_account_disconnect(account);
        finish(TRUE, "stopped");
    }
    if (!purple_plugin_unload(plugin))
        finish(FALSE, "plugin unload");
    purple_core_quit();
    return 0;
}
