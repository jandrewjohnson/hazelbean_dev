"""Build base_data/base_data_layers.qgz: a QGIS project of every map layer the dataset manifests list.

The project mirrors base_data: a group per folder of each ref path (crops / spam / yield), the layers in it in natural
order, every group collapsed and every layer switched off. A categorical raster is drawn with its legend (the colours and
"<id> <name>" of <name>_base_data_legend.csv; a POG small enough to read whole lists only the classes it holds, since one
legend can serve several rasters), a continuous raster with the colour ramp its manifest row names
(hb.get_color_ramp_stops, its stops listed in the layer tree), and a vector as QGIS draws it. Each layer's metadata
(Layer Properties, Metadata) holds what the folder's readme says of the file: its ref path as the title, the description,
units, variable class, tier, legend, colour ramp and code as the abstract, the licence, and the data source as the rights.
Paths are stored relative to the project, so it opens wherever base_data sits. Tables are not map layers and are left out.

Run it with the devstack's Python (it needs hazelbean), after an ingestion has changed a manifest:

    python build_base_data_qgis_project.py [base_data_dir] [QGIS .app/Contents folder]

A project someone keeps by hand (base_data/lu_selection.qgz) is never rebuilt, since a rebuild would lose everything they
did in it. Layers are added to it instead, styled as above, at the top of its layer tree and switched off, and the rest
of the project is left as its last save had it. Layers it already holds are skipped, and the project as it was is kept
beside it as <name>_before_add.qgz. Save it in QGIS first, and reopen it afterwards (an unsaved session saved later would
overwrite the addition):

    python build_base_data_qgis_project.py --add-to ~/Files/base_data/lu_selection.qgz <ref_path> [<ref_path> ...]

It works in two steps, since QGIS's own Python has no hazelbean and the devstack's has no qgis: this process reads the
manifests, legends and colour ramp stops, then runs itself under QGIS's Python (headless), handing those over on stdin,
and that process writes the project.
"""
import json
import os
import subprocess
import sys

OUTPUT_NAME = "base_data_layers.qgz"
PRESENT_CLASSES_MAX_CELLS = 1e9  # a categorical POG of at most this many cells lists only the classes it holds (read exactly, in under a minute)


def read_layers(base_data_dir, ref_paths=None):
    """Every manifest row that is a map layer (or only those of ref_paths), as a dict the QGIS step can use without hazelbean."""
    import hazelbean as hb
    from hazelbean import base_data_processing as store

    layers, left_out, listed = [], [], set()
    for manifest_path in hb.find_base_data_manifests(base_data_dir):
        legends = {}
        for row in store._read_manifest(manifest_path).to_dict("records"):
            if ref_paths is not None and row["ref_path"] not in ref_paths:
                continue
            listed.add(row["ref_path"])
            path = os.path.join(base_data_dir, *row["ref_path"].split("/"))
            if row["kind"] not in ("pog", "tileset", "vector"):
                left_out.append(f"{row['ref_path']} ({row['kind']}, not a map layer)")
                continue
            if not os.path.exists(path):
                left_out.append(f"{row['ref_path']} (not on this machine)")
                continue
            layer = dict(row, classes=None, stops=None)
            if row["legend"]:
                if row["legend"] not in legends:
                    legend = store.read_base_data_legend(os.path.join(os.path.dirname(manifest_path), row["legend"]))
                    legends[row["legend"]] = [[int(r["id"]), r["color"], f"{r['id']} {r['name']}"] for r in legend.to_dict("records")]
                layer["classes"] = legends[row["legend"]]
                rows, cols = hb.get_shape_from_dataset_path(path)
                if row["kind"] == "pog" and rows * cols <= PRESENT_CLASSES_MAX_CELLS:  # a legend shared by several rasters lists classes this one lacks
                    present = {int(value) for value in hb.unique_raster_values_path(path)}
                    layer["classes"] = [c for c in layer["classes"] if c[0] in present]
            elif row["color_ramp"]:
                try:
                    layer["stops"] = hb.get_color_ramp_stops(row["color_ramp"], *(hb.get_raster_range(row["ref_path"]) or (None, None)))
                except ValueError as e:  # a ramp whose range the raster does not record
                    left_out.append(f"{row['ref_path']} is drawn without its colour ramp ({e})")
            layers.append(layer)
    left_out += [f"{ref_path} (in no manifest)" for ref_path in ref_paths or [] if ref_path not in listed]
    layers.sort(key=lambda layer: store._natural_sort_key(layer["ref_path"]))
    return layers, left_out


def find_qgis():
    """The Contents folder of the newest QGIS in /Applications."""
    import glob
    apps = sorted(glob.glob("/Applications/QGIS*.app/Contents"))
    if not apps:
        raise FileNotFoundError("No QGIS in /Applications: give the .app/Contents folder as the second argument.")
    return apps[-1]


def run_under_qgis(qgis_dir, base_data_dir, layers, project_path=None):
    """Run this file under QGIS's Python, headless, with the layers on stdin. That Python starts only in QGIS's own environment."""
    python = sorted(p for p in os.listdir(os.path.join(qgis_dir, "MacOS")) if p.startswith("python3."))[-1]
    env = dict(HOME=os.path.expanduser("~"), PATH="/usr/bin:/bin", QT_QPA_PLATFORM="offscreen", PYTHONHOME=os.path.join(qgis_dir, "Frameworks"),
               PYTHONPATH=os.pathsep.join([os.path.join(qgis_dir, "Resources", python, "site-packages"), os.path.join(qgis_dir, "Resources", "python")]),
               GDAL_DATA=os.path.join(qgis_dir, "Resources", "qgis", "gdal"), PROJ_DATA=os.path.join(qgis_dir, "Resources", "qgis", "proj"))
    # QGIS's prefix is the .app itself: from Contents/MacOS it looks for Contents/MacOS/Contents/Resources, so it finds no srs.db (every CRS is written with srsid 0) and loads half its providers (XYZ layers are invalid).
    result = subprocess.run([os.path.join(qgis_dir, "MacOS", python), os.path.abspath(__file__), "--write", os.path.dirname(qgis_dir), base_data_dir] + ([project_path] if project_path else []),
                            input=json.dumps(layers), env=env, capture_output=True, text=True)
    print("\n".join(line for line in result.stdout.splitlines() if line.startswith("QGIS:")))
    if result.returncode:
        raise RuntimeError(result.stderr[-3000:])


def read_qgz(path):
    """The files in a .qgz, by name."""
    import zipfile
    with zipfile.ZipFile(path) as z:
        return {name: z.read(name) for name in z.namelist()}


def write_kept_project(project, project_path, saved):
    """Write a project someone keeps by hand, then put back, as saved, what only QGIS desktop writes and a headless write
    leaves out (the map view, view docks, the legacy legend). saved is read_qgz of the file before. Runs under QGIS's Python."""
    import zipfile
    from qgis.PyQt.QtXml import QDomDocument

    if not project.write(project_path):
        raise RuntimeError(f"QGIS could not write {project_path}: {project.error()}")
    members = read_qgz(project_path)
    doc, saved_doc = (QDomDocument() for _ in range(2))
    doc.setContent(next(data for name, data in members.items() if name.endswith(".qgs")))
    saved_doc.setContent(next(data for name, data in saved.items() if name.endswith(".qgs")))
    children = doc.documentElement().childNodes()
    written, node, carried = {children.item(i).nodeName() for i in range(children.length())}, saved_doc.documentElement().firstChild(), []
    while not node.isNull():
        if node.isElement() and node.nodeName() not in written:
            doc.documentElement().appendChild(doc.importNode(node, True))
            carried.append(node.nodeName())
        node = node.nextSibling()
    with zipfile.ZipFile(project_path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, bytes(doc.toByteArray(2)) if name.endswith(".qgs") else data)
    return carried


def ramp_renderer(layer, stops):
    """A raster layer's renderer for the stops of hb.get_color_ramp_stops, each stop listed in the layer tree. Runs under QGIS's Python."""
    from qgis.core import QgsColorRampShader, QgsRasterShader, QgsSingleBandPseudoColorRenderer
    from qgis.PyQt.QtGui import QColor

    def label(i):  # what the layer tree says of a stop: the transparent zero and the faint stops beside it by name, the rest by value
        value, _, alpha = stops[i]
        if alpha == 0:
            return "0 (transparent)"
        if (i > 0 and stops[i - 1][2] == 0) or (i + 1 < len(stops) and stops[i + 1][2] == 0):
            return "just above 0" if value > 0 else "just below 0"
        return f"{value:.4g}" + (" and above" if i == len(stops) - 1 else " and below" if i == 0 and alpha else "")
    items = [QgsColorRampShader.ColorRampItem(value, QColor(r, g, b, alpha), label(i)) for i, (value, (r, g, b), alpha) in enumerate(stops)]
    ramp = QgsColorRampShader(items[0].value, items[-1].value)
    ramp.setColorRampType(QgsColorRampShader.Type.Interpolated)
    ramp.setColorRampItemList(items)
    settings = ramp.legendSettings()  # list the stops in the layer tree: the continuous bar shows neither the transparent zero nor the middle stop
    settings.setUseContinuousLegend(False)
    ramp.setLegendSettings(settings)
    shader = QgsRasterShader()
    shader.setRasterShaderFunction(ramp)
    renderer = QgsSingleBandPseudoColorRenderer(layer.dataProvider(), 1, shader)
    renderer.setClassificationMin(items[0].value)
    renderer.setClassificationMax(items[-1].value)
    return renderer


def write_project(prefix_path, base_data_dir, layers, project_path=None):
    """The QGIS step: the project from the layers or, given project_path, the layers it lacks added to that project. Runs under QGIS's Python."""
    from qgis.core import (Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransformContext, QgsPalettedRasterRenderer, QgsProject,
                           QgsProviderRegistry, QgsProviderSublayerDetails, QgsRasterLayer)
    from qgis.PyQt.QtGui import QColor

    QgsApplication.setPrefixPath(prefix_path, True)
    app = QgsApplication([], False)
    app.initQgis()
    project = QgsProject.instance()
    already_in = []
    if project_path:  # kept by hand: open it as last saved and only add to it
        saved = read_qgz(project_path)
        if not project.read(project_path):
            raise RuntimeError(f"QGIS could not read {project_path}: {project.error()}")
        present = {os.path.realpath(layer.source().split("|")[0]) for layer in project.mapLayers().values()}
        already_in = [row["ref_path"] for row in layers if os.path.realpath(os.path.join(base_data_dir, *row["ref_path"].split("/"))) in present]
        layers = [row for row in layers if row["ref_path"] not in already_in]
    else:
        project.setCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
        project.setTitle("TEEMs base data: every layer the dataset manifests list")
        project.setFilePathStorage(Qgis.FilePathType.Relative)
    root = project.layerTreeRoot()
    added = []

    def add(layer, row):
        metadata = layer.metadata()
        metadata.setTitle(row["ref_path"])
        facts = [("Units", row["units"]), ("Variable class", row["variable_class"]), ("Tier", row["tier"]), ("Legend", row["legend"]), ("Colour ramp", row["color_ramp"]),
                 ("Code", row["code"])]
        metadata.setAbstract(row["description"] + "\n\n" + "\n".join(f"{name}: {value}" for name, value in facts if value))
        metadata.setLicenses([row["license"]])
        metadata.setRights([row["data_source"]])
        layer.setMetadata(metadata)
        project.addMapLayer(layer, False)
        if project_path:  # at the top of the tree, in the order given, for its keeper to place
            node = root.insertLayer(len(added), layer)
        else:
            group = root
            for part in os.path.dirname(row["ref_path"]).split("/"):
                group = group.findGroup(part) if part in [child.name() for child in group.children()] else group.addGroup(part)
                group.setExpanded(False)
            node = group.addLayer(layer)
        added.append(layer.name())
        node.setItemVisibilityChecked(False)
        node.setExpanded(False)

    counts, unopened = dict(rasters=0, vectors=0, with_legend=0, with_colour_ramp=0), []
    for row in layers:
        path = os.path.join(base_data_dir, *row["ref_path"].split("/"))
        stem = os.path.splitext(os.path.basename(row["ref_path"]))[0]
        if row["kind"] == "vector":
            sublayers = QgsProviderRegistry.instance().querySublayers(path)
            for sublayer in sublayers:
                layer = sublayer.toLayer(QgsProviderSublayerDetails.LayerOptions(QgsCoordinateTransformContext()))
                if layer is None or not layer.isValid():
                    unopened.append(f"{row['ref_path']}:{sublayer.name()}")
                    continue
                layer.setName(stem if len(sublayers) == 1 else f"{stem} ({sublayer.name()})")
                add(layer, row)
                counts["vectors"] += 1
            continue
        layer = QgsRasterLayer(path, stem)
        if not layer.isValid():
            unopened.append(row["ref_path"])
            continue
        if row["classes"]:
            classes = [QgsPalettedRasterRenderer.Class(float(value), QColor(color), name) for value, color, name in row["classes"]]
            layer.setRenderer(QgsPalettedRasterRenderer(layer.dataProvider(), 1, classes))
            counts["with_legend"] += 1
        elif row["stops"]:
            layer.setRenderer(ramp_renderer(layer, row["stops"]))
            counts["with_colour_ramp"] += 1
        add(layer, row)
        counts["rasters"] += 1

    output_path = project_path or os.path.join(base_data_dir, OUTPUT_NAME)
    if project_path:
        carried = write_kept_project(project, project_path, saved)
    elif not project.write(output_path):
        raise RuntimeError(f"QGIS could not write {output_path}")
    print(f"QGIS: wrote {output_path}; {counts}; {len(unopened)} that QGIS could not open: {unopened}")
    if project_path:
        print(f"QGIS: added {added}; already in the project, skipped: {already_in}; carried over as saved: {carried}")
    app.exitQgis()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--write"]:
        write_project(sys.argv[2], sys.argv[3], json.loads(sys.stdin.read()), *sys.argv[4:5])
    elif sys.argv[1:2] == ["--add-to"]:
        import shutil
        project_path, ref_paths = os.path.abspath(os.path.expanduser(sys.argv[2])), sys.argv[3:]
        base_data_dir = os.path.join(os.path.expanduser("~"), "Files", "base_data")
        layers, left_out = read_layers(base_data_dir, ref_paths)
        for line in left_out:
            print("  " + line)
        shutil.copy2(project_path, os.path.splitext(project_path)[0] + "_before_add.qgz")
        run_under_qgis(find_qgis(), base_data_dir, layers, project_path)
    else:
        base_data_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.expanduser("~"), "Files", "base_data")
        layers, left_out = read_layers(base_data_dir)
        print(f"{len(layers)} map layers in the manifests of {base_data_dir}; left out or incomplete: {len(left_out)}")
        for line in left_out:
            print("  " + line)
        run_under_qgis(sys.argv[2] if len(sys.argv) > 2 else find_qgis(), base_data_dir, layers)
