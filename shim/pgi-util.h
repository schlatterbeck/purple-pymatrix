#ifndef PGI_UTIL_H
#define PGI_UTIL_H

#include <glib.h>
#include "pgi-types.h"

G_BEGIN_DECLS

void pgi_debug(PgiDebugLevel level, const char *category, const char *message);
const char *pgi_user_dir(void);
void pgi_add_account_option_string(const char *label, const char *key, const char *default_value);
void pgi_add_account_option_bool(const char *label, const char *key, gboolean default_value);
void pgi_add_account_option_int(const char *label, const char *key, int default_value);

void pgi_add_action(const char *name, const char *label);

G_END_DECLS

#endif
