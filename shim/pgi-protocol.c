#include "pgi-private.h"

G_DEFINE_ABSTRACT_TYPE(PgiProtocol, pgi_protocol, G_TYPE_OBJECT)

static PgiProtocol *instance;
static gboolean signals_connected;

enum { SIGNAL_CONVERSATION_UPDATED, SIGNAL_CONVERSATION_CREATED, SIGNAL_CONVERSATION_DELETED, N_SIGNALS };
static guint signals[N_SIGNALS];

static void
pgi_protocol_class_init(PgiProtocolClass *klass)
{
    signals[SIGNAL_CONVERSATION_UPDATED] = g_signal_new(
        "conversation-updated", G_TYPE_FROM_CLASS(klass), G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
        G_TYPE_NONE, 4, PGI_TYPE_CONNECTION, G_TYPE_BOOLEAN, G_TYPE_STRING, G_TYPE_INT);
    signals[SIGNAL_CONVERSATION_CREATED] = g_signal_new(
        "conversation-created", G_TYPE_FROM_CLASS(klass), G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
        G_TYPE_NONE, 3, PGI_TYPE_CONNECTION, G_TYPE_BOOLEAN, G_TYPE_STRING);
    signals[SIGNAL_CONVERSATION_DELETED] = g_signal_new(
        "conversation-deleted", G_TYPE_FROM_CLASS(klass), G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
        G_TYPE_NONE, 3, PGI_TYPE_CONNECTION, G_TYPE_BOOLEAN, G_TYPE_STRING);
}

static void
emit_conversation_signal(guint signal, PurpleConversation *conv)
{
    PurpleAccount *account;
    PurpleConnection *gc;
    g_autoptr(PgiConnection) wrapper = NULL;

    if (instance == NULL)
        return;
    account = purple_conversation_get_account(conv);
    gc = account != NULL ? purple_account_get_connection(account) : NULL;
    if (gc == NULL)
        return;
    wrapper = pgi_connection_new_from_purple(gc);
    g_signal_emit(instance, signal, 0, wrapper, purple_conversation_get_type(conv) == PURPLE_CONV_TYPE_CHAT,
                  purple_conversation_get_name(conv));
}

static void
on_conversation_deleted(PurpleConversation *conv, gpointer data)
{
    emit_conversation_signal(signals[SIGNAL_CONVERSATION_DELETED], conv);
}

static void
on_conversation_created(PurpleConversation *conv, gpointer data)
{
    PurpleAccount *account;
    PurpleConnection *gc;
    g_autoptr(PgiConnection) wrapper = NULL;

    if (instance == NULL)
        return;
    account = purple_conversation_get_account(conv);
    gc = account != NULL ? purple_account_get_connection(account) : NULL;
    if (gc == NULL)
        return;
    wrapper = pgi_connection_new_from_purple(gc);
    g_signal_emit(instance, signals[SIGNAL_CONVERSATION_CREATED], 0, wrapper,
                  purple_conversation_get_type(conv) == PURPLE_CONV_TYPE_CHAT,
                  purple_conversation_get_name(conv));
}

static void
on_conversation_updated(PurpleConversation *conv, PurpleConvUpdateType type, gpointer data)
{
    PurpleAccount *account;
    PurpleConnection *gc;
    g_autoptr(PgiConnection) wrapper = NULL;

    if (type != PURPLE_CONV_UPDATE_UNSEEN || instance == NULL)
        return;
    account = purple_conversation_get_account(conv);
    gc = account != NULL ? purple_account_get_connection(account) : NULL;
    if (gc == NULL)
        return;
    wrapper = pgi_connection_new_from_purple(gc);
    g_signal_emit(instance, signals[SIGNAL_CONVERSATION_UPDATED], 0, wrapper,
                  purple_conversation_get_type(conv) == PURPLE_CONV_TYPE_CHAT,
                  purple_conversation_get_name(conv),
                  /* Pidgin keeps the number of unseen messages here; other UIs may not set it (0). */
                  GPOINTER_TO_INT(purple_conversation_get_data(conv, "unseen-count")));
}

static void
pgi_protocol_init(PgiProtocol *self)
{
}

/**
 * pgi_set_protocol:
 * @protocol: (nullable): the protocol implementation libpurple should call, or
 *   %NULL to detach the current one
 *
 * Registers the (single) protocol implementation. The shim keeps a strong
 * reference until it is replaced or cleared.
 */
void
pgi_set_protocol(PgiProtocol *protocol)
{
    g_return_if_fail(protocol == NULL || PGI_IS_PROTOCOL(protocol));
    purple_signals_disconnect_by_handle(&instance);
    signals_connected = FALSE;
    g_set_object(&instance, protocol);
}

PgiProtocol *
pgi_protocol_get_instance(void)
{
    return instance;
}

/* Plugins load while the core starts, before libpurple registers its conversation signals,
 * so this is called later, when an account logs in. */
void
pgi_protocol_connect_signals(void)
{
    if (signals_connected || instance == NULL)
        return;
    signals_connected = TRUE;
    purple_signal_connect(purple_conversations_get_handle(), "conversation-updated", &instance,
                          PURPLE_CALLBACK(on_conversation_updated), NULL);
    purple_signal_connect(purple_conversations_get_handle(), "conversation-created", &instance,
                          PURPLE_CALLBACK(on_conversation_created), NULL);
    purple_signal_connect(purple_conversations_get_handle(), "deleting-conversation", &instance,
                          PURPLE_CALLBACK(on_conversation_deleted), NULL);
}
