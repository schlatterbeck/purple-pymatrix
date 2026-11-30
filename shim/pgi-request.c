/* Dialogs (purple_request_action) with a callback into Python. */
#include "pgi-private.h"

typedef struct {
    PurpleConnection *gc;
    PgiRequestCallback callback;
    gpointer user_data;
    GDestroyNotify destroy;
} PgiRequest;

static GSList *requests;

static void
request_free(PgiRequest *request)
{
    requests = g_slist_remove(requests, request);
    if (request->destroy != NULL)
        request->destroy(request->user_data);
    g_free(request);
}

/* One callback per button, and the button index is not taken from the argument: Pidgin passes its own
 * (reversed) button numbering there, but calls the callback that belongs to the pressed button. */
static void
request_answered(PgiRequest *request, int action)
{
    PgiRequestCallback callback = request->callback;
    gpointer user_data = request->user_data;

    /* Free first: the callback may open the next dialog. */
    request->destroy = NULL;
    request_free(request);
    if (callback != NULL)
        callback(action, user_data);
}

static void
request_answered_first(void *data, int ignored)
{
    request_answered(data, 0);
}

static void
request_answered_second(void *data, int ignored)
{
    request_answered(data, 1);
}

/**
 * pgi_connection_request_choice:
 * @self: a #PgiConnection
 * @title: window title
 * @primary: main text
 * @secondary: (nullable): detail text
 * @first: label of the first button (answer 0)
 * @second: label of the second button (answer 1)
 * @callback: (scope notified) (closure user_data) (destroy destroy): called with the answer
 * @user_data: data for @callback
 * @destroy: (nullable): called when @user_data is no longer needed
 * @error: return location for a #GError
 *
 * Shows a dialog with two buttons.
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_request_choice(PgiConnection *self, const char *title, const char *primary,
                              const char *secondary, const char *first, const char *second,
                              PgiRequestCallback callback, gpointer user_data,
                              GDestroyNotify destroy, GError **error)
{
    PurpleConnection *gc;
    PgiRequest *request;

    g_return_val_if_fail(PGI_IS_CONNECTION(self), FALSE);
    gc = pgi_connection_resolve(self, error);
    if (gc == NULL)
        return FALSE;
    request = g_new0(PgiRequest, 1);
    request->gc = gc;
    request->callback = callback;
    request->user_data = user_data;
    request->destroy = destroy;
    requests = g_slist_prepend(requests, request);
    purple_request_action(gc, title, primary, secondary, 0, purple_connection_get_account(gc), NULL, NULL,
                          request, 2, first, G_CALLBACK(request_answered_first), second,
                          G_CALLBACK(request_answered_second));
    return TRUE;
}

void
pgi_requests_drop(PurpleConnection *gc)
{
    GSList *l, *next;

    purple_request_close_with_handle(gc);
    for (l = requests; l != NULL; l = next) {
        next = l->next;
        if (((PgiRequest *)l->data)->gc == gc)
            request_free(l->data);
    }
}

void
pgi_requests_drop_all(void)
{
    while (requests != NULL) {
        PurpleConnection *gc = ((PgiRequest *)requests->data)->gc;

        pgi_requests_drop(gc);
    }
}

/**
 * pgi_connection_close_requests:
 * @self: a #PgiConnection
 * @error: return location for a #GError
 *
 * Closes the open dialogs of this connection without calling their callbacks.
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_close_requests(PgiConnection *self, GError **error)
{
    PurpleConnection *gc;

    g_return_val_if_fail(PGI_IS_CONNECTION(self), FALSE);
    gc = pgi_connection_resolve(self, error);
    if (gc == NULL)
        return FALSE;
    pgi_requests_drop(gc);
    return TRUE;
}

/**
 * pgi_connection_open_uri:
 * @self: a #PgiConnection
 * @uri: a web address
 * @error: return location for a #GError
 *
 * Asks the user interface to open @uri in a web browser.
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_open_uri(PgiConnection *self, const char *uri, GError **error)
{
    PurpleConnection *gc;

    g_return_val_if_fail(PGI_IS_CONNECTION(self), FALSE);
    gc = pgi_connection_resolve(self, error);
    if (gc == NULL)
        return FALSE;
    purple_notify_uri(gc, uri);
    return TRUE;
}

/**
 * pgi_connection_notify_info:
 * @self: a #PgiConnection
 * @title: window title
 * @primary: main text
 * @secondary: (nullable): detail text
 * @error: return location for a #GError
 *
 * Shows an informational message to the user.
 *
 * Returns: %TRUE on success
 */
gboolean
pgi_connection_notify_info(PgiConnection *self, const char *title, const char *primary,
                           const char *secondary, GError **error)
{
    PurpleConnection *gc;

    g_return_val_if_fail(PGI_IS_CONNECTION(self), FALSE);
    gc = pgi_connection_resolve(self, error);
    if (gc == NULL)
        return FALSE;
    purple_notify_info(gc, title, primary, secondary);
    return TRUE;
}
