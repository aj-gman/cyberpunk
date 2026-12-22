#!/usr/bin/env python3
"""
Extract every renderable layer from an Azgaar Fantasy-Map-Generator .map save
(tested on v1.163.1) into standalone, faithfully styled SVG files.

Usage: python3 fmg_extract_map.py SAVE.map --out DIR

Outputs (canvas coordinates, viewBox 0 0 W H), whichever the save contains:
  basemap.svg    ocean + landmass + coastline
  cultures.svg   socioeconomic (cultures) fills          - only if the save drew them
  religions.svg  influence (religions) fills             - only if the save drew them
  states.svg     state fills (state<N> paths)            - political / influence-by-state
  provinces.svg  province fills                          - only if the save drew them
  borders.svg    state + province borders
  zones.svg      district zones, shape only (fill dropped)
  routes.svg     roads + trails + searoutes, named
  burgicons.svg  town/city icons
  labels.svg     state / province / added labels with embedded fonts and text paths
  tables.json    cultures, religions, states, provinces, zones tables from the save

FMG only writes a layer's geometry when that layer was visible when the save
was made: a save with Cultures hidden has an empty <g id="cultures"/>, and no
amount of post-processing recovers it. Re-save with the layer visible instead.

The tile grid used by the viewer is 8x the native canvas: multiply by 8
(or pass --scale 8) to get 15360x8640 coordinates.
"""
import argparse, copy, json, os, re, sys
import xml.etree.ElementTree as ET

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

HERE = os.path.dirname(os.path.abspath(__file__))
HATCHING_DEFS_PATH = os.path.join(HERE, "fmg_hatching_defs.svg")
BURG_SPRITES_PATH = os.path.join(HERE, "fmg_burg_sprites.svg")

# Rules from FMG src/index.css that affect faithful rendering. The save stores
# per-layer attributes inline, but these stylesheet rules live only in the app.
FMG_CSS = """
#coastline { fill: none; stroke-linejoin: round; }
#landmass { mask: url(#land); fill-rule: evenodd; }
#cultures, #religions, #cults, #relig { mask: url(#land); stroke-linejoin: round; fill-rule: evenodd; }
#labels { text-anchor: middle; dominant-baseline: central; paint-order: stroke; stroke-linejoin: round; }
#labels text[data-label-shape="point"] { dominant-baseline: alphabetic; }
#borders, #routes { fill: none; }
#oceanLayers { fill-rule: evenodd; }
"""

# Hatching fills name a derived pattern in full, e.g. "url(#hatch2-d52d0a-s192)":
# base pattern, optional ink hex, optional background hex, optional rotation in
# degrees, optional tile size in percent. The base patterns live in the app, not
# in the save, so they ship next to this script (fmg_hatching_defs.svg).
HATCH_FILL = re.compile(
    r"^url\(#(hatch\d+)"
    r"(?:-([0-9a-f]{6})(?:-([0-9a-f]{6}))?)?"
    r"(?:-r([1-9]\d?|1[0-7]\d|180))?"
    r"(?:-s(2[5-9]|[3-9]\d|[1-9]\d\d|1000))?\)$"
)
HATCH_BASE = re.compile(r"^hatch\d+$")


def q(tag):
    return "{%s}%s" % (SVG_NS, tag)


def load_tables(text):
    """Read the save's JSON table lines (everything after the SVG document)."""
    tables = {"cultures": [], "religions": [], "states": [], "provinces": [],
              "zones": [], "routes": [], "added": [], "fonts": []}
    for line in text.split("\n"):
        s = line.strip()
        if not s or s[0] not in "[{":
            continue
        try:
            v = json.loads(s)
        except ValueError:
            continue
        if not isinstance(v, list):
            continue
        entries = [e for e in v if isinstance(e, dict)]
        if not entries:
            continue
        keys = set().union(*(set(e.keys()) for e in entries))
        if "family" in keys:
            tables["fonts"] = v
        elif "base" in keys:
            tables["cultures"] = v
        elif "diplomacy" in keys or ("neighbors" in keys and "fullName" in keys):
            tables["states"] = v
        elif "deity" in keys:
            tables["religions"] = v
        elif "burgs" in keys and "fullName" in keys:
            tables["provinces"] = v
        elif "points" in keys and "group" in keys and "length" in keys:
            tables["routes"] = v
        elif {"i", "name", "type", "color", "cells"} <= keys and "label" not in keys:
            tables["zones"] = v
        elif "label" in keys and "x" in keys:
            tables["added"] = v
    return tables


def load_save(path):
    text = open(path, encoding="utf-8").read()
    version = text.split("\n", 1)[0].split("|")[0]
    svg_start = text.index("<svg")
    svg_end = text.rindex("</svg>") + len("</svg>")
    root = ET.fromstring(text[svg_start:svg_end])
    tables = load_tables(text[svg_end:])
    return version, root, tables


def find(root, gid):
    for e in root.iter():
        if e.get("id") == gid:
            return e
    return None


def collect_defs(root):
    """Map def id -> element for everything under the save's <defs>."""
    defs = {}
    defs_el = next((c for c in root if c.tag == q("defs")), None)
    if defs_el is not None:
        for e in defs_el.iter():
            i = e.get("id")
            if i:
                defs[i] = e
    return defs


def referenced_ids(el):
    ids = set()
    for e in el.iter():
        for k, v in e.attrib.items():
            for m in re.finditer(r"url\(#([^)]+)\)", v):
                ids.add(m.group(1))
            if k in ("href", "{%s}href" % XLINK_NS) and v.startswith("#"):
                ids.add(v[1:])
        if e.tag == q("style") and e.text:
            for m in re.finditer(r"url\(#([^)]+)\)", e.text):
                ids.add(m.group(1))
    return ids


def build_svg(width, height, groups, save_defs, hatch_defs, font_css=None):
    svg = ET.Element(q("svg"), {
        "width": str(width), "height": str(height),
        "viewBox": "0 0 %s %s" % (width, height), "version": "1.1"})
    defs = ET.SubElement(svg, q("defs"))
    style = ET.SubElement(defs, q("style"))
    style.text = FMG_CSS + (font_css or "")
    need = set()
    selfcontained = set()
    for g in groups:
        need |= referenced_ids(g)
        for e in g.iter():
            if e.get("id"):
                selfcontained.add(e.get("id"))
    for m in re.finditer(r"url\(#([^)]+)\)", FMG_CSS + (font_css or "")):
        need.add(m.group(1))
    need -= selfcontained
    placed = set()

    def place(did):
        if did in placed:
            return
        el = save_defs.get(did)
        if el is None:
            el = hatch_defs.get(did)
        if el is None:
            print("  warning: unresolved def #%s" % did, file=sys.stderr)
            return
        el = copy.deepcopy(el)
        placed.add(did)
        for ref in referenced_ids(el):
            place(ref)
        defs.append(el)

    for did in sorted(need):
        place(did)
    for g in groups:
        svg.append(g)
    return svg


def font_face_css(fonts, families):
    """Build @font-face CSS from the save's embedded font table for the latin subset."""
    css = []
    for fam in families:
        entries = [f for f in (fonts or []) if f.get("family") == fam and "U+0000-00FF" in f.get("unicodeRange", "")]
        if not entries:
            entries = [f for f in (fonts or []) if f.get("family") == fam]
        for f in entries[:1]:
            src = f.get("src", "")
            m = re.search(r"url\((https://[^)]+)\)", src)
            if m:
                css.append("@font-face{font-family:'%s';src:url('%s') format('woff2');}" % (fam, m.group(1)))
    return "\n".join(css)


def set_names(group, items, id_prefix, key="name"):
    """Attach data-name from save data to elements named <prefix><i>."""
    by_i = {it.get("i"): it for it in (items or []) if isinstance(it, dict)}
    n = 0
    for e in group.iter():
        eid = e.get("id", "")
        m = re.fullmatch(r"%s(\d+)" % id_prefix, eid)
        if m and int(m.group(1)) in by_i:
            name = by_i[int(m.group(1))].get(key)
            if name:
                e.set("data-name", name)
                n += 1
    return n


def derived_hatch(hatch_defs, fill_id):
    """Build the pattern a derived hatching id names, mirroring FMG's Hatches.recolor."""
    match = HATCH_FILL.match("url(#%s)" % fill_id)
    if not match:
        return None
    base_id, color, background, angle, size = match.groups()
    base = hatch_defs.get(base_id)
    if base is None:
        return None
    color = "#" + color if color else "#000000"
    background = "#" + background if background else ""
    angle = int(angle) if angle else 0
    size = int(size) if size else 100
    pattern = copy.deepcopy(base)
    pattern.set("id", fill_id)
    for el in pattern.iter():
        st = el.get("style") or ""
        if st:
            el.set("style", st.replace("black", color))
        if el.get("fill") == "black":
            el.set("fill", color)
        if el.get("stroke") == "black":
            el.set("stroke", color)
    if background:
        rect = ET.Element(q("rect"), {"width": base.get("width") or "4",
                                      "height": base.get("height") or "4",
                                      "fill": background})
        pattern.insert(0, rect)
    transforms = [
        angle and "rotate(%d)" % angle,
        base.get("patternTransform"),
        size != 100 and "scale(%s)" % (size / 100),
    ]
    transforms = [t for t in transforms if t]
    if transforms:
        pattern.set("patternTransform", " ".join(transforms))
    return pattern


def add_derived_hatches(groups, save_defs, hatch_defs):
    """Create every derived hatching pattern the given groups reference."""
    added = 0
    for fill_id in sorted(referenced_ids_from(groups)):
        if fill_id in save_defs or fill_id in hatch_defs:
            continue
        pattern = derived_hatch(hatch_defs, fill_id)
        if pattern is None:
            continue
        hatch_defs[fill_id] = pattern
        added += 1
    return added


def referenced_ids_from(groups):
    ids = set()
    for g in groups:
        ids |= referenced_ids(g)
    return ids


def serialize(svg, path, scale):
    if scale != 1:
        svg.set("width", str(int(float(svg.get("width")) * scale)))
        svg.set("height", str(int(float(svg.get("height")) * scale)))
        g = ET.Element(q("g"), {"transform": "scale(%s)" % scale})
        for child in list(svg):
            if child.tag != q("defs"):
                svg.remove(child)
                g.append(child)
        svg.append(g)
    ET.ElementTree(svg).write(path, xml_declaration=True, encoding="unicode", default_namespace=None)
    print("wrote", path)


def load_hatch_defs():
    """Base hatch patterns plus the burg/port sprite symbols, both app-side in FMG."""
    defs = {}
    root = ET.fromstring(open(HATCHING_DEFS_PATH, encoding="utf-8").read())
    for e in root.iter():
        if e.get("id") and HATCH_BASE.match(e.get("id")):
            defs[e.get("id")] = e
    if os.path.exists(BURG_SPRITES_PATH):
        sprites = ET.fromstring(open(BURG_SPRITES_PATH, encoding="utf-8").read())
        for e in sprites.iter():
            if e.get("id"):
                defs[e.get("id")] = e
    return defs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("save")
    ap.add_argument("--out", default=".")
    ap.add_argument("--scale", type=int, default=1)
    args = ap.parse_args()

    version, root, tables = load_save(args.save)
    width, height = root.get("width"), root.get("height")
    print("FMG save version %s, canvas %sx%s" % (version, width, height))

    save_defs = collect_defs(root)
    hatch_defs = load_hatch_defs()
    viewbox = find(root, "viewbox")
    if viewbox is None:
        print("no #viewbox group in this save", file=sys.stderr)
        sys.exit(1)

    def grab(*gids, required=False):
        for gid in gids:
            for e in viewbox:
                if e.get("id") == gid:
                    return copy.deepcopy(e)
            el = find(viewbox, gid)
            if el is not None:
                return copy.deepcopy(el)
        if required:
            print("  warning: group %s missing" % "/".join(gids), file=sys.stderr)
        return None

    def has_content(el):
        if el is None:
            return False
        return len(list(el.iter())) > 1

    layers = {}

    bm = [g for g in (grab("ocean"), grab("landmass"), grab("coastline")) if g is not None]
    if bm:
        layers["basemap"] = bm

    cults = grab("cultures", "cults")
    if has_content(cults):
        set_names(cults, tables["cultures"], "culture")
        layers["cultures"] = [cults]
    elif cults is not None:
        print("  note: cultures layer is empty in this save (hidden when saved)", file=sys.stderr)

    relig = grab("religions", "relig")
    if has_content(relig):
        set_names(relig, tables["religions"], "religion")
        layers["religions"] = [relig]
    elif relig is not None:
        print("  note: religions layer is empty in this save (hidden when saved)", file=sys.stderr)

    states = grab("statesBody")
    if not has_content(states):
        states = grab("states")
    if has_content(states):
        n = set_names(states, tables["states"], "state")
        print("  states: %d named from save data" % n)
        layers["states"] = [states]

    provinces = grab("provincesBody")
    if has_content(provinces):
        set_names(provinces, tables["provinces"], "province")
        layers["provinces"] = [provinces]

    borders = grab("borders")
    if has_content(borders):
        for sub in borders:
            if not list(sub.iter(q("path"))) or not any(p.get("d") for p in sub.iter(q("path"))):
                print("  note: %s is empty in this save" % sub.get("id"), file=sys.stderr)
        layers["borders"] = [borders]

    zones = grab("zones")
    if has_content(zones):
        n = set_names(zones, tables["zones"], "zone")
        # Zones are district hit areas, not paint. The save fills each zone
        # with a hatch (FMG stores the district colour that way), and drawn
        # over the state/faction fills it reads as dots that muddy the map
        # underneath. Keep the shape, drop the paint: the viewer glows the
        # shape on hover and takes the name from the zones table.
        for path in zones.iter(q("path")):
            path.set("fill", "none")
            for attr in ("fill-opacity", "fill-rule"):
                path.attrib.pop(attr, None)
        print("  zones: %d named from save data (fills dropped)" % n)
        layers["zones"] = [zones]

    routes = grab("routes")
    if has_content(routes):
        n = set_names(routes, tables["routes"], "route")
        print("  routes: %d named from save data" % n)
        layers["routes"] = [routes]

    burgicons = grab("burgIcons")
    if has_content(burgicons):
        visible = [g for g in burgicons.iter(q("g")) if g.get("data-group") == "icons" and g.get("opacity") not in (None, "0")]
        print("  burgIcons: %d visible icon groups" % len(visible))
        layers["burgicons"] = [burgicons]

    labels = grab("labels")
    if has_content(labels):
        css = font_face_css(tables["fonts"], {"Anta", "Orbitron"} & {
            g.get("font-family") for g in labels.iter(q("g")) if g.get("font-family")})
        layers["labels"] = [labels]
        layers["__labels_css"] = css or ""
    else:
        layers.pop("__labels_css", None)

    labels_css = layers.pop("__labels_css", "")

    for name, groups in layers.items():
        add_derived_hatches(groups, save_defs, hatch_defs)
        svg = build_svg(width, height, groups, save_defs, hatch_defs,
                        font_css=labels_css if name == "labels" else None)
        serialize(svg, "%s/%s.svg" % (args.out, name), args.scale)

    tables_out = {k: v for k, v in tables.items() if k != "fonts"}
    with open("%s/tables.json" % args.out, "w", encoding="utf-8") as fh:
        json.dump(tables_out, fh, indent=1)
    print("wrote", "%s/tables.json" % args.out)


if __name__ == "__main__":
    main()
