#ifndef PGI_PROTOCOL_H
#define PGI_PROTOCOL_H

#include <glib-object.h>
#include "pgi-types.h"
#include "pgi-account.h"
#include "pgi-connection.h"

G_BEGIN_DECLS

#define PGI_TYPE_PROTOCOL (pgi_protocol_get_type())
G_DECLARE_DERIVABLE_TYPE(PgiProtocol, pgi_protocol, PGI, PROTOCOL, GObject)

/**
 * PgiProtocolClass:
 * @login: libpurple asked to connect @account; report progress on the connection
 * @close: libpurple is closing @connection; stop all work before returning
 * @send_im: send @message to @who; return > 0 on success, < 0 (-errno) on failure
 * @join_chat: join the chat/room named @room
 * @chat_leave: leave chat @chat_id
 * @chat_send: send @message to chat @chat_id; return >= 0 on success
 * @send_typing: tell @who that the local user is typing; return the seconds after which libpurple should repeat
 *   a %PGI_TYPING_TYPING notice (0: never)
 * @set_chat_topic: change the topic of chat @chat_id
 * @activate_action: the user picked the account action registered as @name (see pgi_add_action())
 * @reject_chat: the user declined the invitation to @room (offered by pgi_connection_got_chat_invite())
 * @node_action: the user picked the buddy list menu entry @action ("leave") of the chat
 *   (@is_chat, @name = the room) or buddy (@name = the user)
 *
 * Virtual methods invoked on the main thread by libpurple. Implementations
 * must not block.
 */
struct _PgiProtocolClass {
    GObjectClass parent_class;

    void (*login)(PgiProtocol *self, PgiAccount *account);
    void (*close)(PgiProtocol *self, PgiConnection *connection);
    int (*send_im)(PgiProtocol *self, PgiConnection *connection, const char *who,
                   const char *message, PgiMessageFlags flags);
    void (*join_chat)(PgiProtocol *self, PgiConnection *connection, const char *room);
    void (*chat_leave)(PgiProtocol *self, PgiConnection *connection, int chat_id);
    int (*chat_send)(PgiProtocol *self, PgiConnection *connection, int chat_id,
                     const char *message, PgiMessageFlags flags);
    guint (*send_typing)(PgiProtocol *self, PgiConnection *connection, const char *who,
                         PgiTypingState state);
    void (*set_chat_topic)(PgiProtocol *self, PgiConnection *connection, int chat_id,
                           const char *topic);
    void (*activate_action)(PgiProtocol *self, PgiConnection *connection, const char *name);
    void (*reject_chat)(PgiProtocol *self, PgiConnection *connection, const char *room);
    void (*node_action)(PgiProtocol *self, PgiConnection *connection, const char *action,
                        gboolean is_chat, const char *name);

    gpointer padding[5];
};

/**
 * PgiProtocol::conversation-updated:
 * @self: the protocol
 * @connection: connection of the conversation's account
 * @is_chat: whether the conversation is a chat (otherwise an IM)
 * @name: conversation name (chat: the room; IM: the other user)
 * @unseen_count: number of unseen messages as tracked by Pidgin (0 when it tracks none or all were seen)
 *
 * The user interface changed whether a conversation has unseen messages
 * (typically: the user looked at it). Emitted for conversations of every
 * protocol; check the account's protocol id.
 */

/**
 * PgiProtocol::conversation-created:
 * @self: the protocol
 * @connection: connection of the conversation's account
 * @is_chat: whether the conversation is a chat (otherwise an IM)
 * @name: conversation name (chat: the room; IM: the other user)
 *
 * A conversation was created (a window may have been opened). Emitted for
 * conversations of every protocol; check the account's protocol id.
 */

/**
 * PgiProtocol::conversation-deleted:
 * @self: the protocol
 * @connection: connection of the conversation's account
 * @is_chat: whether the conversation is a chat (otherwise an IM)
 * @name: conversation name (chat: the room; IM: the other user)
 *
 * A conversation is about to be deleted (its window was closed). Emitted for conversations of every
 * protocol; check the account's protocol id.
 */

void pgi_set_protocol(PgiProtocol *protocol);

G_END_DECLS

#endif
