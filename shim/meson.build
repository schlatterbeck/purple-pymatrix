pgi_headers = files('pgi.h', 'pgi-types.h', 'pgi-account.h', 'pgi-connection.h',
                    'pgi-protocol.h', 'pgi-util.h')
pgi_sources = files('pgi-account.c', 'pgi-connection.c', 'pgi-protocol.c',
                    'pgi-prpl.c', 'pgi-request.c', 'pgi-util.c')

pgi_enums = gnome.mkenums_simple('pgi-enums',
  sources: ['pgi-types.h'],
  identifier_prefix: 'Pgi',
  symbol_prefix: 'pgi',
  header_prefix: '#include "pgi-types.h"')

pgi_lib = shared_library('purple-gi', pgi_sources, pgi_enums,
  dependencies: [purple, glib, gobject],
  install: true,
  install_dir: support_dir,
  install_rpath: '$ORIGIN')

pgi_gir = gnome.generate_gir(pgi_lib,
  sources: [pgi_headers, pgi_sources, pgi_enums],
  namespace: 'Pgi',
  nsversion: '1.0',
  identifier_prefix: 'Pgi',
  symbol_prefix: 'pgi',
  includes: ['GObject-2.0'],
  dependencies: [purple, glib, gobject],
  extra_args: ['--warn-all'],
  install: true,
  install_dir_gir: false,
  install_dir_typelib: support_dir)
