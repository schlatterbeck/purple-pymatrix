/* Types shared by the whole Pgi API. Only GLib/GObject types may appear in
 * public headers so that g-ir-scanner never needs to parse libpurple headers
 * for the public API surface. */
#ifndef PGI_TYPES_H
#define PGI_TYPES_H

#include <glib-object.h>

G_BEGIN_DECLS

#define PGI_ERROR (pgi_error_quark())
GQuark pgi_error_quark(void);

/**
 * PgiError:
 * @PGI_ERROR_NO_ACCOUNT: the libpurple account no longer exists
 * @PGI_ERROR_NOT_CONNECTED: the account has no active connection
 * @PGI_ERROR_INVALID_ARGUMENT: an argument was rejected
 * @PGI_ERROR_NO_CHAT: no open chat with that id
 *
 * Error codes of the %PGI_ERROR domain.
 */
typedef enum {
    PGI_ERROR_NO_ACCOUNT,
    PGI_ERROR_NOT_CONNECTED,
    PGI_ERROR_INVALID_ARGUMENT,
    PGI_ERROR_NO_CHAT,
} PgiError;

/**
 * PgiConnectionState:
 * @PGI_CONNECTION_STATE_DISCONNECTED: not connected
 * @PGI_CONNECTION_STATE_CONNECTED: fully connected
 * @PGI_CONNECTION_STATE_CONNECTING: connection in progress
 *
 * Mirrors %PurpleConnectionState.
 */
typedef enum {
    PGI_CONNECTION_STATE_DISCONNECTED = 0,
    PGI_CONNECTION_STATE_CONNECTED = 1,
    PGI_CONNECTION_STATE_CONNECTING = 2,
} PgiConnectionState;

/**
 * PgiConnectionError:
 * @PGI_CONNECTION_ERROR_NETWORK: temporary network failure (libpurple reconnects)
 * @PGI_CONNECTION_ERROR_INVALID_USERNAME: username is malformed
 * @PGI_CONNECTION_ERROR_AUTHENTICATION_FAILED: wrong credentials
 * @PGI_CONNECTION_ERROR_AUTHENTICATION_IMPOSSIBLE: server offers no usable authentication
 * @PGI_CONNECTION_ERROR_ENCRYPTION: TLS/encryption failure
 * @PGI_CONNECTION_ERROR_INVALID_SETTINGS: bad account settings
 * @PGI_CONNECTION_ERROR_OTHER: anything else
 *
 * Reason passed to pgi_connection_report_error().
 */
typedef enum {
    PGI_CONNECTION_ERROR_NETWORK = 0,
    PGI_CONNECTION_ERROR_INVALID_USERNAME = 1,
    PGI_CONNECTION_ERROR_AUTHENTICATION_FAILED = 2,
    PGI_CONNECTION_ERROR_AUTHENTICATION_IMPOSSIBLE = 3,
    PGI_CONNECTION_ERROR_ENCRYPTION = 5,
    PGI_CONNECTION_ERROR_INVALID_SETTINGS = 7,
    PGI_CONNECTION_ERROR_OTHER = 16,
} PgiConnectionError;

/**
 * PgiMessageFlags:
 * @PGI_MESSAGE_NONE: no flags
 * @PGI_MESSAGE_SEND: outgoing message
 * @PGI_MESSAGE_RECV: incoming message
 * @PGI_MESSAGE_SYSTEM: system message
 * @PGI_MESSAGE_NICK: message mentions the local user
 * @PGI_MESSAGE_NO_LOG: do not write to the log
 * @PGI_MESSAGE_ERROR: error message
 * @PGI_MESSAGE_DELAYED: message was delayed (history/backfill)
 * @PGI_MESSAGE_REMOTE_SEND: message sent by the local user from another device
 *
 * Subset of %PurpleMessageFlags.
 */
typedef enum /*< flags >*/ {
    PGI_MESSAGE_NONE = 0,
    PGI_MESSAGE_SEND = 1 << 0,
    PGI_MESSAGE_RECV = 1 << 1,
    PGI_MESSAGE_SYSTEM = 1 << 2,
    PGI_MESSAGE_NICK = 1 << 3,
    PGI_MESSAGE_NO_LOG = 1 << 4,
    PGI_MESSAGE_ERROR = 1 << 5,
    PGI_MESSAGE_DELAYED = 1 << 6,
    PGI_MESSAGE_REMOTE_SEND = 1 << 7,
} PgiMessageFlags;

/**
 * PgiChatUserFlags:
 * @PGI_CHAT_USER_NONE: ordinary member
 * @PGI_CHAT_USER_VOICE: voiced member
 * @PGI_CHAT_USER_OP: operator/moderator
 *
 * Badge of a user in a chat's user list.
 */
typedef enum /*< flags >*/ {
    PGI_CHAT_USER_NONE = 0,
    PGI_CHAT_USER_VOICE = 1 << 0,
    PGI_CHAT_USER_OP = 1 << 1,
} PgiChatUserFlags;

/**
 * PgiDebugLevel:
 * @PGI_DEBUG_MISC: verbose
 * @PGI_DEBUG_INFO: informational
 * @PGI_DEBUG_WARNING: warning
 * @PGI_DEBUG_ERROR: error
 *
 * Level for pgi_debug().
 */
typedef enum {
    PGI_DEBUG_MISC,
    PGI_DEBUG_INFO,
    PGI_DEBUG_WARNING,
    PGI_DEBUG_ERROR,
} PgiDebugLevel;

/**
 * PgiTypingState:
 * @PGI_TYPING_NONE: not typing
 * @PGI_TYPING_TYPING: currently typing
 * @PGI_TYPING_TYPED: stopped typing for a moment
 *
 * Mirrors %PurpleTypingState.
 */
typedef enum {
    PGI_TYPING_NONE = 0,
    PGI_TYPING_TYPING = 1,
    PGI_TYPING_TYPED = 2,
} PgiTypingState;

G_END_DECLS

#endif
