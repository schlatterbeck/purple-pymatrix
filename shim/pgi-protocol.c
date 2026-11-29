#include "pgi-private.h"

G_DEFINE_ABSTRACT_TYPE(PgiProtocol, pgi_protocol, G_TYPE_OBJECT)

static PgiProtocol *instance;

static void
pgi_protocol_class_init(PgiProtocolClass *klass)
{
}

static void
pgi_protocol_init(PgiProtocol *self)
{
}

/**
 * pgi_set_protocol:
 * @protocol: (nullable): the protocol implementation libpurple should call, or
 *   %NULL to detach the current one
 *
 * Registers the (single) protocol implementation. The shim keeps a strong
 * reference until it is replaced or cleared.
 */
void
pgi_set_protocol(PgiProtocol *protocol)
{
    g_return_if_fail(protocol == NULL || PGI_IS_PROTOCOL(protocol));
    g_set_object(&instance, protocol);
}

PgiProtocol *
pgi_protocol_get_instance(void)
{
    return instance;
}
