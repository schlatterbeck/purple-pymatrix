#ifndef PGI_CONNECTION_H
#define PGI_CONNECTION_H

#include <glib-object.h>
#include "pgi-types.h"
#include "pgi-account.h"

G_BEGIN_DECLS

#define PGI_TYPE_CONNECTION (pgi_connection_get_type())
G_DECLARE_FINAL_TYPE(PgiConnection, pgi_connection, PGI, CONNECTION, GObject)

PgiConnection *pgi_connection_new(PgiAccount *account);
PgiAccount *pgi_connection_get_account(PgiConnection *self);
gboolean pgi_connection_set_state(PgiConnection *self, PgiConnectionState state, GError **error);
gboolean pgi_connection_update_progress(PgiConnection *self, const char *text, gsize step, gsize count, GError **error);
gboolean pgi_connection_report_error(PgiConnection *self, PgiConnectionError reason, const char *description, GError **error);
gboolean pgi_connection_got_im(PgiConnection *self, const char *who, const char *message, PgiMessageFlags flags, gint64 mtime, GError **error);
gboolean pgi_connection_got_joined_chat(PgiConnection *self, int chat_id, const char *name, GError **error);
gboolean pgi_connection_got_chat_in(PgiConnection *self, int chat_id, const char *who, const char *message, PgiMessageFlags flags, gint64 mtime, GError **error);
gboolean pgi_connection_got_chat_left(PgiConnection *self, int chat_id, GError **error);

G_END_DECLS

#endif
