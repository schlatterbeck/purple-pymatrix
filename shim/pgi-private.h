/* Internal header: the only place where libpurple types meet Pgi types. */
#ifndef PGI_PRIVATE_H
#define PGI_PRIVATE_H

#include <purple.h>
#include "pgi.h"

G_BEGIN_DECLS

/* Wrappers hold names, never libpurple pointers: they are re-resolved on
 * every call, so a wrapper that outlives its account fails with
 * PGI_ERROR_NO_ACCOUNT instead of touching freed memory. */
PurpleAccount *pgi_account_resolve(PgiAccount *self, GError **error);
PurpleConnection *pgi_connection_resolve(PgiConnection *self, GError **error);
PgiAccount *pgi_account_new_from_purple(PurpleAccount *account);
PgiConnection *pgi_connection_new_from_purple(PurpleConnection *gc);

/* Currently registered protocol implementation, or NULL. Transfer none. */
PgiProtocol *pgi_protocol_get_instance(void);
void pgi_protocol_connect_signals(void);

/* Protocol table handed to libpurple by the host plugin. */
PurplePluginProtocolInfo *pgi_prpl_get_info(void);
/* Drops account options added by pgi_add_account_option_*(). */
void pgi_prpl_reset(void);
/* Account actions (Accounts menu) for PurplePluginInfo.actions. */
GList *pgi_prpl_actions(PurplePlugin *plugin, gpointer context);
/* Closes the dialogs of a connection that is going away and frees their callbacks. */
void pgi_requests_drop(PurpleConnection *gc);
/* Closes and frees all dialogs (plugin unload). */
void pgi_requests_drop_all(void);

G_END_DECLS

#endif
