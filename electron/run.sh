#!/bin/sh
# Run the desktop app from this checkout; its studio comes from the same checkout (animator/ and web/ one folder up).
#   electron/run.sh [arguments for the app]       ELECTRON=/path/to/electron to use another Electron
# Environment: ANIMATOR_URL (where the studio is or goes), ANIMATOR_HOME (its data), ANIMATOR_OZONE (x11, the default, wayland
# or auto). See README.md, "Desktop app".

# On some desktops GTK unloads the modules named in its settings while Chromium starts, with callbacks still queued; holding
# them in GTK_MODULES for the life of the process prevents the crash (the same guard the Portage launchers of other
# Electron apps here carry).
for module in colorreload-gtk-module window-decorations-gtk-module appmenu-gtk-module; do
    if [ -f "/usr/lib64/gtk-3.0/modules/lib${module}.so" ]; then
        case ":${GTK_MODULES-}:" in
            *":${module}:"*) ;;
            *) GTK_MODULES="${GTK_MODULES:+${GTK_MODULES}:}${module}" ;;
        esac
    fi
done
export GTK_MODULES

# Since Electron 38 Chromium picks Wayland itself in a Wayland session, before any script of the app runs, and only a flag
# on the command line is read in time. The global menu bar needs X11, so say so here (ANIMATOR_OZONE=wayland for Wayland;
# auto leaves the choice to Electron). Without the flag the app starts itself over once with it.
case "${ANIMATOR_OZONE:-x11}" in
    x11|wayland) set -- "--ozone-platform=${ANIMATOR_OZONE:-x11}" "$@" ;;
esac

exec "${ELECTRON:-electron-44}" "$(dirname "$0")" "$@"
