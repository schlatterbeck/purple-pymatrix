/* Host plugin: the libpurple-visible part of the Matrix plugin.
 *
 * libpurple 2 has no Python loader, so this plugin embeds CPython, makes the
 * Pgi typelib and the purple_matrix package importable, and lets the Python
 * side register itself through Pgi.set_protocol(). All protocol callbacks live
 * in libpurple-gi (see shim/pgi-prpl.c).
 */
#include <Python.h>
#include <dlfcn.h>
#include <gmodule.h>
#include <purple.h>

#include "../shim/pgi-private.h"

#define PYMATRIX_PLUGIN_ID "prpl-pymatrix"
#define PYMATRIX_DEBUG "pymatrix"
#define PYMATRIX_MODULE "purple_matrix.plugin"

static gboolean python_ready;

static char *
find_support_dir(void)
{
    Dl_info info;
    g_autofree char *plugin_dir = NULL;

    if (!dladdr((void *)find_support_dir, &info) || info.dli_fname == NULL)
        return NULL;
    plugin_dir = g_path_get_dirname(info.dli_fname);
    return g_build_filename(plugin_dir, "pymatrix", NULL);
}

static gboolean
start_python(void)
{
    PyConfig config;
    PyStatus status;

    if (Py_IsInitialized())
        return TRUE;

    /* Python extension modules expect the libpython symbols to be globally
     * visible, but libpurple dlopen()s plugins RTLD_LOCAL. */
    if (dlopen(PYMATRIX_PYTHON_SONAME, RTLD_NOW | RTLD_GLOBAL) == NULL) {
        purple_debug_error(PYMATRIX_DEBUG, "cannot globalise %s: %s\n",
                           PYMATRIX_PYTHON_SONAME, dlerror());
        return FALSE;
    }

    PyConfig_InitPythonConfig(&config);
    config.parse_argv = 0;
    config.install_signal_handlers = 0; /* the signal handlers belong to Pidgin */
    status = Py_InitializeFromConfig(&config);
    PyConfig_Clear(&config);
    if (PyStatus_Exception(status)) {
        purple_debug_error(PYMATRIX_DEBUG, "Python init failed: %s\n",
                           status.err_msg != NULL ? status.err_msg : "unknown error");
        return FALSE;
    }

    /* Release the GIL taken by initialisation; every later entry into Python,
     * including PyGObject's vfunc closures, acquires it explicitly. */
    PyEval_SaveThread();
    return TRUE;
}

/* Must hold the GIL. */
static gboolean
prepend_sys_path(const char *dir)
{
    PyObject *path = PySys_GetObject("path"); /* borrowed */
    PyObject *entry = PyUnicode_FromString(dir);
    gboolean ok = path != NULL && entry != NULL && PyList_Insert(path, 0, entry) == 0;

    Py_XDECREF(entry);
    return ok;
}

/* Calls purple_matrix.plugin.<function>() and returns whether it succeeded. */
static gboolean
call_python(const char *function, const char *support_dir)
{
    PyGILState_STATE gil = PyGILState_Ensure();
    PyObject *module = NULL, *result = NULL;
    gboolean ok = FALSE;

    if (support_dir != NULL) {
        /* Later entries end up first: development override, our package, vendored dependencies. */
        g_autofree char *site_dir = g_build_filename(support_dir, "site-packages", NULL);
        g_autofree char *python_dir = g_build_filename(support_dir, "python", NULL);
        const char *extra = g_getenv("PYMATRIX_PYTHONPATH");

        if (!prepend_sys_path(site_dir) || !prepend_sys_path(python_dir))
            goto out;
        if (extra != NULL && !prepend_sys_path(extra))
            goto out;
    }

    module = PyImport_ImportModule(PYMATRIX_MODULE);
    if (module == NULL)
        goto out;
    result = PyObject_CallMethod(module, function, NULL);
    ok = result != NULL && PyObject_IsTrue(result) == 1;

out:
    if (PyErr_Occurred()) {
        PyErr_Print();
        ok = FALSE;
    }
    Py_XDECREF(result);
    Py_XDECREF(module);
    PyGILState_Release(gil);
    return ok;
}

static gboolean
plugin_load(PurplePlugin *plugin)
{
    g_autofree char *support_dir = find_support_dir();
    const char *old_typelib_path = g_getenv("GI_TYPELIB_PATH");
    g_autofree char *typelib_path = NULL;

    if (support_dir == NULL) {
        purple_debug_error(PYMATRIX_DEBUG, "cannot locate support directory\n");
        return FALSE;
    }

    /* CPython cannot be unloaded, so neither can the code that embeds it. */
    g_module_make_resident(plugin->handle);

    if (!start_python())
        return FALSE;

    typelib_path = old_typelib_path != NULL
        ? g_strconcat(support_dir, ":", old_typelib_path, NULL)
        : g_strdup(support_dir);
    g_setenv("GI_TYPELIB_PATH", typelib_path, TRUE);

    if (!call_python("load", support_dir)) {
        purple_debug_error(PYMATRIX_DEBUG, "Python plugin failed to load\n");
        pgi_set_protocol(NULL);
        pgi_prpl_reset();
        return FALSE;
    }
    python_ready = TRUE;
    return TRUE;
}

static gboolean
plugin_unload(PurplePlugin *plugin)
{
    if (python_ready) {
        if (!call_python("unload", NULL))
            purple_debug_error(PYMATRIX_DEBUG, "Python plugin failed to unload cleanly\n");
        python_ready = FALSE;
    }
    pgi_set_protocol(NULL);
    pgi_prpl_reset();
    return TRUE;
}

static PurplePluginInfo info = {
    .magic = PURPLE_PLUGIN_MAGIC,
    .major_version = PURPLE_MAJOR_VERSION,
    .minor_version = PURPLE_MINOR_VERSION,
    .type = PURPLE_PLUGIN_PROTOCOL,
    .priority = PURPLE_PRIORITY_DEFAULT,
    .id = PYMATRIX_PLUGIN_ID,
    .name = "Matrix (Python)",
    .version = "0.0.1",
    .summary = "Matrix protocol plugin implemented in Python",
    .description = "Text messaging over the Matrix protocol. The protocol logic runs in an embedded Python interpreter.",
    .author = "purple-matrix developers",
    .homepage = "https://example.invalid/purple-matrix",
    .load = plugin_load,
    .unload = plugin_unload,
};

static void
init_plugin(PurplePlugin *plugin)
{
    info.extra_info = pgi_prpl_get_info();
    info.actions = pgi_prpl_actions;
}

PURPLE_INIT_PLUGIN(pymatrix, init_plugin, info)
