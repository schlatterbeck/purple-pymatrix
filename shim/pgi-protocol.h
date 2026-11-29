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

    gpointer padding[8];
};

void pgi_set_protocol(PgiProtocol *protocol);

G_END_DECLS

#endif
