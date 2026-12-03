# Notes for RustGIS

What building this plugin showed about RustGIS's plugin API, for the RustGIS maintainers. Each
one is something the plugin works around today.

## A file field for command dialogs

Tools get a `file` parameter with a Browse button; command dialogs don't (`file` is left out
of `commands[].form`). Only a command can add layers to an empty map, though, so opening a
model, the first thing anyone does, has no Browse. The plugin shows the system's Open dialog
itself from its own process (`plugin/swmm6/picker.py`), which works but leaves the RustGIS
window waiting, and unable to redraw, until the dialog closes, and has to close the dialog
before the command's 2-minute limit. A `file` field in command dialogs (with `mode: path`
for process plugins) would let RustGIS show its own dialog first.

## Tools on an empty map

`gp.run` refuses a tool when the map has no layers ("the map has no layers"), even a tool
with no layer parameters, such as one that opens a file. Letting tools without layer inputs
run on an empty map would let Open be a background tool with progress.

## Saving GeoPackage edits

The model's layers are GeoPackage tables added with `gpkg.addLayer`. `gpkg.saveEdits` is
reserved to the user, so before a run the plugin asks the user to save their edits (Edit ›
Save Edits) rather than saving them itself. That is the right default. A plugin-scoped
permission to save edits to a GeoPackage the plugin itself added would let Run do it in one
click.

## Long commands

The desktop app runs commands on its window thread with a 2-minute limit. A simulation runs
in a program of its own that the Run command waits for (up to 75 s) and then leaves running;
Refresh Results picks it up. A way for a command to start a tool (with progress) and have
RustGIS run a follow-up command when it ends would remove the second click.
