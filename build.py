#!/usr/bin/env python3
"""
Rebuilds the whole repo from the .deb files in ./debs

    python3 build.py

What it does
  * reads the real control file out of every .deb (so IDs, versions and
    dependencies always match the package - no hand-edited Packages)
  * renames debs to clean names (no spaces, no weird characters)
  * writes Packages, Packages.gz, Packages.bz2 and Release
  * generates icons/<id>.png for packages that have no icon
  * generates depictions/<id>/index.html (static, works on old UIWebView)
  * generates index.html
Edit repo-meta.json for names / descriptions / links, then run again.
Only needs Python 3 and Pillow (pip install pillow) for generated icons.
"""
import bz2, gzip, hashlib, html, io, json, os, re, shutil, sys, tarfile, time
from collections import OrderedDict

ROOT = os.path.dirname(os.path.abspath(__file__))
DEBS = os.path.join(ROOT, "debs")
ICONS = os.path.join(ROOT, "icons")
DEPS = os.path.join(ROOT, "depictions")
SHOTS = os.path.join(ROOT, "screenshots")

META = json.load(open(os.path.join(ROOT, "repo-meta.json"), encoding="utf-8"))
REPO = META["repo"]
BASE = REPO["url"].rstrip("/")

# packages every Cydia install already gets from the default repos
EXTERNAL_OK = set("""mobilesubstrate preferenceloader applist curl openssl libactivator cydia
firmware appsync gsc.ipad gsc.wildcat cy+model.ipad cy+cpu.arm64 cy+cpu.arm64e
cy+os.ios cy+kernel.darwin cy+lib.corefoundation""".split())


# ---------------------------------------------------------------- deb reading
def read_control(path):
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != b"!<arch>\n":
        raise ValueError("not an ar archive")
    pos = 8
    while pos + 60 <= len(data):
        name = data[pos:pos + 16].decode().strip().rstrip("/")
        size = int(data[pos + 48:pos + 58].decode().strip())
        body = data[pos + 60:pos + 60 + size]
        pos += 60 + size + (size & 1)
        if name.startswith("control.tar"):
            t = tarfile.open(fileobj=io.BytesIO(body), mode="r:*")
            for m in t.getmembers():
                if m.name.lstrip("./") == "control":
                    return t.extractfile(m).read().decode("utf-8", "replace")
    raise ValueError("no control file")


def parse_control(text):
    fields, last = OrderedDict(), None
    for line in text.split("\n"):
        if not line.strip():
            continue
        if line[0] in " \t" and last:
            fields[last] += "\n" + line
        elif ":" in line:
            last, v = line.split(":", 1)
            fields[last.strip()] = v.strip()
    return fields


REL = re.compile(r"\(\s*([<>=]{1,3})\s*([^)\s]+)\s*\)")


def fix_rel(value):
    """firmware(<==7.9) / firmware (>=7.9) -> firmware (<= 7.9) style that apt accepts"""
    def sub(m):
        op = m.group(1)
        op = {"<==": "<=", ">==": ">=", "=<": "<=", "=>": ">="}.get(op, op)
        return "(%s %s)" % (op, m.group(2))
    return REL.sub(sub, value)


def split_ver(v):
    epoch = 0
    if ":" in v:
        e, v = v.split(":", 1)
        epoch = int(e) if e.isdigit() else 0
    rev = ""
    if "-" in v:
        v, rev = v.rsplit("-", 1)
    return epoch, v, rev


def _order(c):
    if c == "~":
        return -1
    if c.isalpha():
        return ord(c)
    return ord(c) + 256


def _cmp_part(a, b):
    while a or b:
        da, db = re.match(r"\D*", a).group(), re.match(r"\D*", b).group()
        a, b = a[len(da):], b[len(db):]
        for i in range(max(len(da), len(db))):
            ca = _order(da[i]) if i < len(da) else 0
            cb = _order(db[i]) if i < len(db) else 0
            if ca != cb:
                return -1 if ca < cb else 1
        na, nb = re.match(r"\d*", a).group(), re.match(r"\d*", b).group()
        a, b = a[len(na):], b[len(nb):]
        ia, ib = int(na or 0), int(nb or 0)
        if ia != ib:
            return -1 if ia < ib else 1
    return 0


def vercmp(a, b):
    ea, va, ra = split_ver(a)
    eb, vb, rb = split_ver(b)
    if ea != eb:
        return -1 if ea < eb else 1
    return _cmp_part(va, vb) or _cmp_part(ra, rb)


class Key(object):
    def __init__(self, v): self.v = v
    def __lt__(self, o): return vercmp(self.v, o.v) < 0


RLINK = {}

# ------------------------------------------------------------------ helpers
def clean_filename(pkg, ver, arch):
    ver = re.sub(r"[^A-Za-z0-9.]+", "-", ver).strip("-")
    return "%s_%s_%s.deb" % (pkg, ver, arch)


def hashes(path):
    b = open(path, "rb").read()
    return (hashlib.md5(b).hexdigest(), hashlib.sha1(b).hexdigest(),
            hashlib.sha256(b).hexdigest(), len(b))


def esc(s):
    return html.escape(s, quote=True)


def human(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return ("%d %s" % (n, u)) if u == "B" else ("%.1f %s" % (n, u))
        n /= 1024.0


def split_desc(text):
    lines = text.split("\n")
    short = lines[0].strip()
    long_ = []
    for l in lines[1:]:
        l = l.strip()
        long_.append("" if l == "." else l)
    return short, " ".join(x for x in long_ if x).strip()


def clauses(dep):
    out = []
    for c in dep.split(","):
        c = c.strip()
        if c:
            out.append([a.strip() for a in c.split("|")])
    return out


def firmware_range(depends):
    lo, hi = None, None
    for alts in clauses(depends):
        if len(alts) != 1:
            continue
        m = re.match(r"firmware\s*\(\s*(>=|>>|<=|<<|=|<|>)\s*([\d.]+)\s*\)", alts[0])
        if not m:
            continue
        op, v = m.group(1), m.group(2)
        key = [int(x) for x in v.split(".")]
        if op in (">=", ">>", ">", "="):
            if lo is None or key > [int(x) for x in lo.split(".")]:
                lo = v
        if op in ("<=", "<<", "<", "="):
            if hi is None or key < [int(x) for x in hi.split(".")]:
                hi = v
            if op == "<<":
                hi = "<" + v
    return lo, hi


def fw_text(lo, hi):
    if lo and hi:
        return ("iOS %s &ndash; %s" % (lo, ("below " + hi[1:]) if hi.startswith("<") else hi))
    if lo:
        return "iOS %s and newer" % lo
    if hi:
        return "iOS below %s" % hi[1:] if hi.startswith("<") else "up to iOS %s" % hi
    return ""


# -------------------------------------------------------------------- icons
PALETTE = [((0x4f, 0x8b, 0xf7), (0x2a, 0x4b, 0xd6)), ((0xff, 0x8a, 0x4c), (0xe0, 0x43, 0x3a)),
           ((0x5c, 0xd6, 0x8a), (0x1f, 0x9d, 0x6a)), ((0xb2, 0x7b, 0xf2), (0x6c, 0x3f, 0xd1)),
           ((0xff, 0xc3, 0x4d), (0xf0, 0x8b, 0x1c)), ((0x4d, 0xd0, 0xe1), (0x1f, 0x7f, 0xb8)),
           ((0xf2, 0x7b, 0xb5), (0xc7, 0x35, 0x7f)), ((0x8d, 0x9b, 0xb0), (0x4d, 0x5a, 0x70))]


def make_icon(pkg, name, dest):
    from PIL import Image, ImageDraw, ImageFont
    h = int(hashlib.md5(pkg.encode()).hexdigest(), 16)
    c1, c2 = PALETTE[h % len(PALETTE)]
    S = 180
    im = Image.new("RGB", (S, S))
    px = im.load()
    for y in range(S):
        for x in range(S):
            t = (x + y) / float(2 * S)
            px[x, y] = tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))
    words = re.findall(r"[A-Za-z0-9]+", name)
    text = ("".join(w[0] for w in words[:2]) if len(words) > 1 else name[:2]).upper() or "?"
    font = None
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/Library/Fonts/Arial Bold.ttf", "C:/Windows/Fonts/arialbd.ttf"):
        if os.path.exists(p):
            font = ImageFont.truetype(p, 84)
            break
    d = ImageDraw.Draw(im)
    if font:
        w = d.textlength(text, font=font)
        d.text(((S - w) / 2, S / 2 - 56), text, font=font, fill=(255, 255, 255))
    else:
        d.text((S / 2 - 20, S / 2 - 8), text, fill=(255, 255, 255))
    im.save(dest, optimize=True)


# ------------------------------------------------------------------ scanning
def scan(DEBS=DEBS):
    entries = []
    for fn in sorted(os.listdir(DEBS)):
        if not fn.endswith(".deb"):
            continue
        p = os.path.join(DEBS, fn)
        if os.path.getsize(p) == 0:
            print("!! skipping empty file", fn)
            continue
        try:
            ctl = parse_control(read_control(p))
        except Exception as e:
            print("!! cannot read", fn, e)
            continue
        entries.append((p, ctl))

    # drop byte-identical duplicates, rename to clean names
    seen, result = {}, []
    for p, ctl in entries:
        md5, sha1, sha256, size = hashes(p)
        if sha256 in seen:
            print("-- duplicate removed:", os.path.basename(p))
            os.remove(p)
            continue
        new = clean_filename(ctl["Package"], ctl["Version"], ctl.get("Architecture", "iphoneos-arm"))
        np_ = os.path.join(DEBS, new)
        if p != np_:
            if os.path.exists(np_):
                print("!! name clash, keeping both:", new)
                np_ = p
            else:
                os.rename(p, np_)
        seen[sha256] = np_
        result.append(dict(ctl=ctl, file=os.path.basename(np_), md5=md5, sha1=sha1, sha256=sha256, size=size))
    return result


# ----------------------------------------------------------------- Packages
DROP = {"Depiction", "Icon", "Filename", "Size", "MD5sum", "SHA1", "SHA256", "Description",
        "Homepage", "Installed-Size"}


def build_packages(items, out=ROOT):
    stanzas = []
    for it in items:
        c, pid = it["ctl"], it["ctl"]["Package"]
        meta = META["packages"].get(pid, {})
        lines = []
        for k, v in c.items():
            if k in DROP:
                continue
            if k == "Name" and meta.get("name"):
                v = meta["name"]
            if k in ("Depends", "Pre-Depends", "Conflicts", "Replaces", "Breaks", "Provides"):
                v = fix_rel(v)
            lines.append("%s: %s" % (k, v))
        if "Name" not in c:
            lines.insert(1, "Name: %s" % meta.get("name", pid))
        ctl_short, _ = split_desc(c["Description"]) if c.get("Description") else ("", "")
        short = meta.get("short") or ctl_short or "No description"
        desc = "Description: " + short
        if meta.get("short") and meta.get("long"):
            desc += "\n" + "\n".join(" " + (l or ".") for l in meta["long"])
        elif not meta.get("short") and c.get("Description") and "\n" in c["Description"]:
            desc = "Description: " + c["Description"]
        lines.append(desc)
        if c.get("Homepage"):
            lines.append("Homepage: " + c["Homepage"])
        lines.append("Depiction: %s/depictions/%s/" % (BASE, pid))
        lines.append("Icon: %s/icons/%s.png" % (BASE, pid))
        if c.get("Installed-Size"):
            lines.append("Installed-Size: " + c["Installed-Size"])
        lines += ["Size: %d" % it["size"], "MD5sum: " + it["md5"], "SHA1: " + it["sha1"],
                  "SHA256: " + it["sha256"], "Filename: debs/" + it["file"]]
        stanzas.append("\n".join(lines))
    text = "\n\n".join(stanzas) + "\n"
    raw = text.encode("utf-8")
    open(os.path.join(out, "Packages"), "wb").write(raw)
    with open(os.path.join(out, "Packages.bz2"), "wb") as f:
        f.write(bz2.compress(raw, 9))
    with open(os.path.join(out, "Packages.gz"), "wb") as f:
        gz = gzip.GzipFile(fileobj=f, mode="wb", compresslevel=9, mtime=0)
        gz.write(raw)
        gz.close()
    return raw


def build_release(raw, archs=("iphoneos-arm",), outdir=ROOT, desc=None):
    files = ["Packages", "Packages.gz", "Packages.bz2"]
    out = ["Origin: %s" % REPO["name"], "Label: %s" % REPO["name"], "Suite: stable", "Version: 1.0",
           "Codename: ios", "Architectures: " + " ".join(archs), "Components: main",
           "Description: %s" % (desc or REPO["tagline"]), "Date: " + time.strftime("%a, %d %b %Y %H:%M:%S UTC", time.gmtime())]
    for title, fn in (("MD5Sum", hashlib.md5), ("SHA1", hashlib.sha1), ("SHA256", hashlib.sha256)):
        out.append(title + ":")
        for f in files:
            b = open(os.path.join(outdir, f), "rb").read()
            out.append(" %s %d %s" % (fn(b).hexdigest(), len(b), f))
    open(os.path.join(outdir, "Release"), "w").write("\n".join(out) + "\n")


# --------------------------------------------------------------- html parts
def footer_html(prefix):
    links = " &middot; ".join('<a href="%s">%s</a>' % (esc(l["url"]), esc(l["name"])) for l in REPO["footer"])
    return ('<div class="footer"><a href="%s">%s</a><br>%s</div>' %
            (prefix, esc(REPO["name"]), links))


def head(title, css, extra=""):
    return ('<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="color-scheme" content="light dark">'
            '<title>%s</title><link rel="stylesheet" href="%s">%s</head>' % (esc(title), css, extra))


def dep_links(value, known, with_fw=False, tags=True):
    rows = []
    for alts in clauses(value):
        if not with_fw and all(a.startswith("firmware") for a in alts):
            continue
        names = [re.match(r"[^\s(]+", a).group() for a in alts]
        satisfiable = any(n in known or n in EXTERNAL_OK for n in names)
        parts = []
        for a, name in zip(alts, names):
            ver = a[len(name):].strip()
            if name in known:
                parts.append('<a href="../%s/">%s</a> %s' % (esc(name), esc(known[name]), esc(ver)))
            elif not tags or name == "firmware":
                parts.append(esc(a))
            elif name in EXTERNAL_OK:
                parts.append('%s %s <span class="tag">Cydia</span>' % (esc(name), esc(ver)))
            elif satisfiable:
                parts.append('%s %s <span class="tag">other repo</span>' % (esc(name), esc(ver)))
            else:
                parts.append('%s %s <span class="tag warn">not in repo</span>' % (esc(name), esc(ver)))
        rows.append(" <i>or</i> ".join(parts))
    return rows


def build_depiction(pid, versions, known_names):
    it = versions[0]
    c = it["ctl"]
    meta = META["packages"].get(pid, {})
    name = meta.get("name") or c.get("Name", pid)
    ctl_short, ctl_long = split_desc(c["Description"]) if c.get("Description") else ("", "")
    short = meta.get("short") or ctl_short or ""
    paragraphs = meta.get("long") or ([ctl_long] if ctl_long else [])
    if not paragraphs and short:
        paragraphs = [short]
    lo, hi = firmware_range(c.get("Depends", ""))
    author = c.get("Author") or c.get("Maintainer") or ""
    author = re.sub(r"\s*<[^>]*>", "", author)

    o = [head(name, "../style.css", '<script src="../compat.js"></script>'), "<body>"]
    o.append('<div class="hero"><img class="icon" src="../../icons/%s.png" alt="">'
             '<h1>%s</h1><p class="sub">%s</p><p class="meta">%s%s</p></div>' %
             (esc(pid), esc(name), esc(short), esc(c["Version"]),
              (" &middot; " + esc(author)) if author else ""))
    if lo or hi:
        o.append('<div class="compat" id="compat" data-min="%s" data-max="%s">Requires %s</div>' %
                 (esc(lo or ""), esc(hi or ""), fw_text(lo, hi)))
    o.append('<h2>Description</h2><div class="group"><div class="row text">%s</div></div>' %
             "".join("<p>%s</p>" % esc(p) for p in paragraphs))

    shots = []
    sd = os.path.join(SHOTS, pid)
    if os.path.isdir(sd):
        shots = sorted(f for f in os.listdir(sd) if f.lower().endswith((".png", ".jpg", ".jpeg")))
    if shots:
        o.append('<h2>Screenshots</h2><div class="shots">%s</div>' %
                 "".join('<img src="../../screenshots/%s/%s" alt="">' % (esc(pid), esc(s)) for s in shots))

    if meta.get("changes"):
        o.append("<h2>Changelog</h2>")
        for ch in meta["changes"]:
            o.append('<div class="group"><div class="row text"><b>%s</b><ul>%s</ul></div></div>' %
                     (esc(ch["version"]), "".join("<li>%s</li>" % esc(i) for i in ch["items"])))

    deps = dep_links(c.get("Depends", ""), known_names)
    conf = dep_links(c.get("Conflicts", ""), known_names, True, False)
    if deps:
        o.append('<h2>Dependencies</h2><div class="group">%s</div>' % "".join('<div class="row">%s</div>' % d for d in deps))
    if conf:
        o.append('<h2>Conflicts with</h2><div class="group">%s</div>' % "".join('<div class="row">%s</div>' % d for d in conf))

    info = [("Package", pid), ("Version", c["Version"]), ("Section", c.get("Section", "")),
            ("Size", human(it["size"])), ("Author", author)]
    same = [v for v in versions if v["ctl"]["Version"] == c["Version"]]
    others = []
    for v in versions:
        if v["ctl"]["Version"] != c["Version"] and v["ctl"]["Version"] not in others:
            others.append(v["ctl"]["Version"])
    if len(same) > 1:
        info.append(("Architectures", ", ".join(v["ctl"].get("Architecture", "iphoneos-arm") for v in same)))
    if others:
        info.append(("Also available", ", ".join(others)))
    o.append('<h2>Information</h2><div class="group">%s</div>' %
             "".join('<div class="row kv"><span>%s</span><b>%s</b></div>' % (k, esc(v)) for k, v in info if v))

    links = list(meta.get("links", []))
    if c.get("Depiction") and "cydia.preloading" not in c["Depiction"] and not links:
        links.append({"name": "Original depiction", "url": c["Depiction"]})
    dl = []
    for v in same:
        label = ""
        if len(same) > 1:
            a = v["ctl"].get("Architecture", "iphoneos-arm")
            label = " &ndash; " + ("rootless (iphoneos-arm64, /var/jb)" if a == "iphoneos-arm64" else "rootful (iphoneos-arm)")
        dl.append('<a class="row link" href="../../debs/%s">Download .deb%s (%s)</a>' % (esc(v["file"]), label, human(v["size"])))
    rl = RLINK.get(pid)
    if rl:
        dl.append('<a class="row link" href="../../rootless/debs/%s">Download .deb &ndash; rootless (iphoneos-arm64, /var/jb) (%s)</a>' % (esc(rl["file"]), human(rl["size"])))
    o.append('<h2>Download</h2><div class="group">%s</div>' % "".join(dl))
    if links:
        o.append('<h2>Links</h2><div class="group">%s</div>' %
                 "".join('<a class="row link" href="%s">%s</a>' % (esc(l["url"]), esc(l["name"])) for l in links))
    o.append(footer_html("../../") + "</body></html>")
    d = os.path.join(DEPS, pid)
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "index.html"), "w", encoding="utf-8").write("\n".join(o))
    return name, short


def build_index(groups, names):
    sections = {}
    for pid, vs in groups.items():
        sections.setdefault(vs[0]["ctl"].get("Section", "Other"), []).append(pid)
    order = ["Tweaks", "Utilities", "System", "Social", "Development"]
    keys = sorted(sections, key=lambda s: (order.index(s) if s in order else 99, s))
    add = "cydia://url/https://cydia.saurik.com/api/share#?source=" + BASE
    o = [head(REPO["name"], "depictions/style.css", '<script src="depictions/compat.js"></script>'), "<body class=\"home\">"]
    o.append('<div class="hero"><img class="icon" src="CydiaIcon.png" alt=""><h1>%s</h1><p class="sub">%s</p>'
             '<p><a class="btn" href="%s">Add to Cydia</a> <a class="btn alt" href="sileo://source/%s">Sileo</a> '
             '<a class="btn alt" href="zbra://sources/add/%s">Zebra</a></p>'
             '<p class="url">%s</p></div>' % (esc(REPO["name"]), esc(REPO["tagline"]), esc(add), BASE, BASE, BASE))
    o.append('<input id="q" class="search" type="search" placeholder="Search %d packages" autocomplete="off">' % len(groups))
    for s in keys:
        o.append('<div class="sec"><h2>%s</h2><div class="group">' % esc(s))
        for pid in sorted(sections[s], key=lambda p: names[p][0].lower()):
            n, short = names[pid]
            o.append('<a class="row pkg" href="depictions/%s/" data-s="%s"><img src="icons/%s.png" alt="">'
                     '<b>%s</b><span>%s</span></a>' % (esc(pid), esc((n + " " + short + " " + pid).lower()), esc(pid), esc(n), esc(short)))
        o.append("</div></div>")
    o.append('<h2>Help</h2><div class="group">'
             '<div class="row text"><b>Old iOS (7.0.6 and lower)</b><p>Install the root certificates, otherwise Cydia can\'t open GitHub '
             'pages and shows a cydia.saurik.com error.</p>'
             '<p><a class="btn small" href="https://cacerts.digicert.com/DigiCertGlobalRootG2.crt.pem">Cert</a> '
             '<a class="btn small alt" href="https://tlsroot.litten.ca">All certs</a></p></div>'
             '<div class="row text"><b>Rootless (Dopamine, palera1n rootless)</b><p>Separate source for Sileo / Zebra: <code>%s/rootless/</code></p></div>'
             '<div class="row text"><b>.deb files</b><p>Need the files? They are all in the repo.</p>'
             '<p><a class="btn small" href="%s/tree/gh-pages/debs">Download</a></p></div></div>' % (BASE, esc(REPO["github"])))
    o.append(footer_html("./") + '<script src="depictions/search.js"></script></body></html>')
    open(os.path.join(ROOT, "index.html"), "w", encoding="utf-8").write("\n".join(o))


# ------------------------------------------------------------------- main
def main():
    items = scan()
    groups = OrderedDict()
    for it in sorted(items, key=lambda i: i["ctl"]["Package"]):
        groups.setdefault(it["ctl"]["Package"], []).append(it)
    for vs in groups.values():
        vs.sort(key=lambda i: i["ctl"].get("Architecture", "") != "iphoneos-arm")
        vs.sort(key=lambda i: Key(i["ctl"]["Version"]), reverse=True)

    # icons
    os.makedirs(ICONS, exist_ok=True)
    known = {}
    for pid, vs in groups.items():
        meta = META["packages"].get(pid, {})
        known[pid] = meta.get("name") or vs[0]["ctl"].get("Name", pid)
        dest = os.path.join(ICONS, pid + ".png")
        if not os.path.exists(dest):
            try:
                make_icon(pid, known[pid], dest)
                print("++ generated icon for", pid)
            except ImportError:
                print("!! Pillow missing, no icon for", pid)

    raw = build_packages(items)
    build_release(raw, ("iphoneos-arm",))

    # rootless: отдельный подрепозиторий <url>/rootless/ (для Sileo / Zebra), Cydia на старых iOS его не видит
    RL = os.path.join(ROOT, "rootless")
    rl_items = scan(os.path.join(RL, "debs")) if os.path.isdir(os.path.join(RL, "debs")) else []
    if rl_items:
        rl_raw = build_packages(rl_items, RL)
        build_release(rl_raw, ("iphoneos-arm64",), RL, REPO["tagline"] + " (rootless)")
    for it in rl_items:
        RLINK[it["ctl"]["Package"]] = it

    # depictions: wipe generated pages, keep shared assets
    for d in os.listdir(DEPS):
        p = os.path.join(DEPS, d)
        if os.path.isdir(p):
            shutil.rmtree(p)
    names = {}
    for pid, vs in groups.items():
        names[pid] = build_depiction(pid, vs, known)
    build_index(groups, names)

    # audit
    provided = set(groups)
    for vs in groups.values():
        for it in vs:
            for k in ("Provides", "Replaces"):
                for alts in clauses(it["ctl"].get(k, "")) if k == "Provides" else []:
                    provided.add(re.match(r"[^\s(]+", alts[0]).group())
    print("\n%d packages, %d debs" % (len(groups), len(items)))
    missing = {}
    for pid, vs in groups.items():
        for alts in clauses(fix_rel(vs[0]["ctl"].get("Depends", ""))):
            ok = False
            for a in alts:
                n = re.match(r"[^\s(]+", a).group()
                if n in provided or n in EXTERNAL_OK:
                    ok = True
            if not ok:
                missing.setdefault(pid, []).append(" | ".join(alts))
    if missing:
        print("\nDependencies that are NOT in this repo and NOT in default Cydia repos:")
        for k, v in missing.items():
            print("  %s -> %s" % (k, ", ".join(v)))


if __name__ == "__main__":
    main()
