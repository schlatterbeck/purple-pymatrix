#ifndef PGI_ACCOUNT_H
#define PGI_ACCOUNT_H

#include <glib-object.h>
#include "pgi-types.h"

G_BEGIN_DECLS

#define PGI_TYPE_ACCOUNT (pgi_account_get_type())
G_DECLARE_FINAL_TYPE(PgiAccount, pgi_account, PGI, ACCOUNT, GObject)

typedef struct _PgiConnection PgiConnection;

PgiAccount *pgi_account_new(const char *username, const char *protocol_id);
const char *pgi_account_get_username(PgiAccount *self);
const char *pgi_account_get_protocol_id(PgiAccount *self);
char *pgi_account_get_password(PgiAccount *self, GError **error);
char *pgi_account_get_string(PgiAccount *self, const char *key, const char *default_value, GError **error);
gboolean pgi_account_set_string(PgiAccount *self, const char *key, const char *value, GError **error);
gboolean pgi_account_get_bool(PgiAccount *self, const char *key, gboolean default_value, GError **error);
int pgi_account_get_int(PgiAccount *self, const char *key, int default_value, GError **error);
PgiConnection *pgi_account_get_connection(PgiAccount *self, GError **error);

G_END_DECLS

#endif
