#ifndef PGI_CONNECTION_H
#define PGI_CONNECTION_H

#include <glib-object.h>
#include "pgi-types.h"
#include "pgi-account.h"

G_BEGIN_DECLS

#define PGI_TYPE_CONNECTION (pgi_connection_get_type())
G_DECLARE_FINAL_TYPE(PgiConnection, pgi_connection, PGI, CONNECTION, GObject)

/**
 * PgiRequestCallback:
 * @choice: index of the button the user pressed (0 or 1)
 * @user_data: the user data given to pgi_connection_request_choice()
 *
 * Called once when the user answers a dialog. Not called if the dialog is closed
 * without an answer (pgi_connection_close_requests(), disconnect).
 */
typedef void (*PgiRequestCallback)(int choice, gpointer user_data);

PgiConnection *pgi_connection_new(PgiAccount *account);
PgiAccount *pgi_connection_get_account(PgiConnection *self);
gboolean pgi_connection_set_state(PgiConnection *self, PgiConnectionState state, GError **error);
gboolean pgi_connection_update_progress(PgiConnection *self, const char *text, gsize step, gsize count, GError **error);
gboolean pgi_connection_set_display_name(PgiConnection *self, const char *name, GError **error);
gboolean pgi_connection_report_error(PgiConnection *self, PgiConnectionError reason, const char *description, GError **error);
gboolean pgi_connection_got_im(PgiConnection *self, const char *who, const char *message, PgiMessageFlags flags, gint64 mtime, GError **error);
gboolean pgi_connection_im_write(PgiConnection *self, const char *conversation, const char *who, const char *message, PgiMessageFlags flags, gint64 mtime, GError **error);
int pgi_connection_add_image(PgiConnection *self, const char *path, GError **error);
void pgi_connection_release_image(PgiConnection *self, int image_id);
gboolean pgi_connection_got_joined_chat(PgiConnection *self, int chat_id, const char *name, GError **error);
gboolean pgi_connection_got_chat_in(PgiConnection *self, int chat_id, const char *who, const char *message, PgiMessageFlags flags, gint64 mtime, GError **error);
gboolean pgi_connection_got_chat_left(PgiConnection *self, int chat_id, GError **error);
gboolean pgi_connection_got_chat_invite(PgiConnection *self, const char *name, const char *inviter, const char *message, const char *room, GError **error);

gboolean pgi_connection_request_choice(PgiConnection *self, const char *title, const char *primary, const char *secondary, const char *first, const char *second, PgiRequestCallback callback, gpointer user_data, GDestroyNotify destroy, GError **error);
gboolean pgi_connection_close_requests(PgiConnection *self, GError **error);
gboolean pgi_connection_open_uri(PgiConnection *self, const char *uri, GError **error);
gboolean pgi_connection_notify_info(PgiConnection *self, const char *title, const char *primary, const char *secondary, GError **error);
gboolean pgi_connection_got_join_chat_failed(PgiConnection *self, const char *room, GError **error);
gboolean pgi_connection_notify_error(PgiConnection *self, const char *title, const char *primary, const char *secondary, GError **error);
gboolean pgi_connection_im_write_system(PgiConnection *self, const char *who, const char *text, PgiMessageFlags flags, gint64 mtime, GError **error);
gboolean pgi_connection_got_typing(PgiConnection *self, const char *who, int timeout, PgiTypingState state, GError **error);
gboolean pgi_connection_got_typing_stopped(PgiConnection *self, const char *who, GError **error);

gboolean pgi_connection_chat_write_system(PgiConnection *self, int chat_id, const char *text, PgiMessageFlags flags, gint64 mtime, GError **error);
gboolean pgi_connection_chat_set_topic(PgiConnection *self, int chat_id, const char *who, const char *topic, GError **error);
gboolean pgi_connection_chat_set_nick(PgiConnection *self, int chat_id, const char *nick, GError **error);
gboolean pgi_connection_chat_add_user(PgiConnection *self, int chat_id, const char *name, PgiChatUserFlags flags, gboolean announce, GError **error);
gboolean pgi_connection_chat_remove_user(PgiConnection *self, int chat_id, const char *name, const char *reason, GError **error);
gboolean pgi_connection_chat_rename_user(PgiConnection *self, int chat_id, const char *old_name, const char *new_name, GError **error);

gboolean pgi_connection_blist_set_chat(PgiConnection *self, const char *room, const char *alias, const char *group, GError **error);
gboolean pgi_connection_blist_set_buddy(PgiConnection *self, const char *who, const char *alias, const char *group, GError **error);
gboolean pgi_connection_blist_prune_buddies(PgiConnection *self, const char *group, const char * const *keep, GError **error);
gboolean pgi_connection_blist_remove_chat(PgiConnection *self, const char *room, GError **error);
gboolean pgi_connection_blist_prune_chats(PgiConnection *self, const char * const *keep_rooms, GError **error);

G_END_DECLS

#endif
