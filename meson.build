project('purple-pymatrix', 'c',
  version: '0.6.10',
  meson_version: '>= 1.0',
  default_options: ['c_std=gnu11', 'warning_level=2'])

gnome = import('gnome')
python = import('python').find_installation('python3')

purple = dependency('purple')
glib = dependency('glib-2.0')
gobject = dependency('gobject-2.0')
gmodule = dependency('gmodule-2.0')
python_embed = python.dependency(embed: true)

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
