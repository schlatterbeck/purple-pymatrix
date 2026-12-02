project('purple-pymatrix', 'c',
  version: '0.7.1',
  meson_version: '>= 1.0',
  default_options: ['c_std=gnu11', 'warning_level=2'])

gnome = import('gnome')
python = import('python').find_installation('python3')

purple = dependency('purple')
glib = dependency('glib-2.0')
gobject = dependency('gobject-2.0')
gmodule = dependency('gmodule-2.0')
gobject_introspection = dependency('gobject-introspection-1.0')
python_embed = python.dependency(embed: true)

# g-ir-scanner needs the *GIR* of GObject (not just the typelib), which some distributions ship in a
# separate development package; without it the build fails deep inside ninja with an unhelpful message.
fs = import('fs')
gir_dirs = [get_option('prefix') / 'share' / 'gir-1.0']
foreach dep : [gobject_introspection, glib]
  gir_dir = dep.get_variable(pkgconfig: 'girdir', default_value: '')
  lib_dir = dep.get_variable(pkgconfig: 'libdir', default_value: '')
  if gir_dir != ''
    gir_dirs += gir_dir
  endif
  if lib_dir != ''
    gir_dirs += lib_dir / 'gir-1.0'
  endif
endforeach
have_gobject_gir = false
foreach dir : gir_dirs
  if fs.exists(dir / 'GObject-2.0.gir')
    have_gobject_gir = true
  endif
endforeach
if not have_gobject_gir
  warning('GObject-2.0.gir was not found. Install gir1.2-glib-2.0-dev (Debian/Ubuntu) or gobject-introspection-devel (Fedora); the Pgi typelib cannot be built without it.')
endif

add_project_arguments('-Wno-unused-parameter', language: 'c')

plugin_dir = get_option('prefix') / get_option('plugin_dir')
support_dir = plugin_dir / 'pymatrix'

subdir('shim')
subdir('host')
subdir('dev')

# Protocol icons: Pidgin looks them up by the name list_icon() returns.
foreach size : ['16', '22', '48']
  install_data('packaging/icons' / size / 'matrix.png',
    install_dir: get_option('prefix') / 'share/pixmaps/pidgin/protocols' / size)
endforeach

if get_option('vendor_deps')
  meson.add_install_script('packaging/vendor-deps.sh', python.full_path(),
    get_option('plugin_dir') / 'pymatrix/site-packages', meson.project_source_root() / 'requirements.txt')
endif

install_subdir('src/purple_matrix',
  install_dir: support_dir / 'python',
  exclude_directories: ['__pycache__'])
