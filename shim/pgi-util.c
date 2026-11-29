#include "pgi-private.h"

/**
 * pgi_debug:
 * @level: severity
 * @category: debug category, shown in the Pidgin debug window
 * @message: the message (a trailing newline is added)
 *
 * Writes to libpurple's debug log.
 */
void
pgi_debug(PgiDebugLevel level, const char *category, const char *message)
{
    PurpleDebugLevel purple_level;

    switch (level) {
    case PGI_DEBUG_MISC: purple_level = PURPLE_DEBUG_MISC; break;
    case PGI_DEBUG_INFO: purple_level = PURPLE_DEBUG_INFO; break;
    case PGI_DEBUG_WARNING: purple_level = PURPLE_DEBUG_WARNING; break;
    default: purple_level = PURPLE_DEBUG_ERROR; break;
    }
    purple_debug(purple_level, category, "%s\n", message);
}

/**
 * pgi_user_dir:
 *
 * Returns: (transfer none): libpurple's per-user configuration directory
 */
const char *
pgi_user_dir(void)
{
    return purple_user_dir();
}
