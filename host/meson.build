python_soname = python.get_variable('INSTSONAME')

host_lib = shared_library('pymatrix', 'pymatrix.c',
  dependencies: [purple, glib, gobject, gmodule, python_embed],
  link_with: pgi_lib,
  include_directories: include_directories('../shim'),
  c_args: ['-DPYMATRIX_PYTHON_SONAME="@0@"'.format(python_soname)],
  name_prefix: '',
  install: true,
  install_dir: plugin_dir,
  install_rpath: '$ORIGIN/pymatrix')
