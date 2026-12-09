"""Fotos außerhalb der Dokumente: photos/<id>.jpg im Repo, im Dokument nur "photo:<id>".
id = FNV-1a 64 (hex, 16 Stellen) der data:-URL – dieselbe Rechnung wie in der App (kurs.html photoId)."""
import base64, json, os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = os.path.join(HERE, "photos")
REF = "photo:"


def photo_id(s):
    h = 0xcbf29ce484222325
    for b in s.encode("utf-8"):
        h ^= b
        h = (h * 0x100000001b3) & 0xffffffffffffffff
    return format(h, "016x")


def walk(v, f):
    if isinstance(v, list): return [walk(x, f) for x in v]
    if isinstance(v, dict): return {k: walk(x, f) for k, x in v.items()}
    if isinstance(v, str): return f(v)
    return v


def out(doc, seen=None):
    """Inline-Bilder als Dateien ablegen und durch Verweise ersetzen. seen sammelt id -> data-URL."""
    def f(x):
        if not x.startswith("data:image/"): return x
        pid = photo_id(x)
        if seen is not None: seen[pid] = x
        p = os.path.join(DIR, pid + ".jpg")
        if not os.path.exists(p):
            os.makedirs(DIR, exist_ok=True)
            open(p, "wb").write(base64.b64decode(x.split(",", 1)[1]))
        return REF + pid
    return walk(doc, f)


def back(doc, known):
    """Verweise, deren Bild bekannt ist (known: id -> data-URL), wieder inline einsetzen."""
    return walk(doc, lambda x: known.get(x[len(REF):], x) if x.startswith(REF) else x)


def file_for(x):
    """Pfad zur Bilddatei für einen Verweis, sonst None."""
    if isinstance(x, str) and x.startswith(REF):
        p = os.path.join(DIR, x[len(REF):] + ".jpg")
        return p if os.path.exists(p) else None
    return None


DAY_META = {"meals", "removed", "fAt", "updatedAt", "date"}


def _j(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False)


def stamp_day(prev, doc, t):
    """Wie stampDay in der App (ab 3.87): Mahlzeiten mit geändertem Inhalt bekommen "at" = t, andere Felder fAt[feld] = t.
    Gestempelt wird nur, was sich geändert hat und noch den alten Stempel trägt (Übernommenes behält seinen Stempel).
    Gibt True zurück, wenn etwas gestempelt wurde."""
    prev = prev or {}
    pm = {m.get("id"): m for m in prev.get("meals") or []}
    ch = False
    for m in doc.get("meals") or []:
        o = pm.get(m.get("id"))
        if o is None or ((m.get("at") or "") == (o.get("at") or "") and _j({**m, "at": 0}) != _j({**o, "at": 0})):
            if m.get("at") != t: m["at"] = t; ch = True
    fat = {**(prev.get("fAt") or {}), **(doc.get("fAt") or {})}
    for k in set(prev) | set(doc):
        if k in DAY_META or _j(prev.get(k)) == _j(doc.get(k)) and (k in prev) == (k in doc): continue
        if (doc.get("fAt") or {}).get(k) and (doc.get("fAt") or {}).get(k) != (prev.get("fAt") or {}).get(k): continue
        fat[k] = t; ch = True
    if fat: doc["fAt"] = fat
    if ch and (doc.get("updatedAt") or "") < t: doc["updatedAt"] = t
    return ch


def merge_day(a, b):
    """Wie mergeDay in der App: Mahlzeiten einzeln (neuerer Stempel "at" gewinnt), andere Felder nach fAt, Löschungen über "removed"."""
    if not a or not b: return a or b
    nw, old = (b, a) if (b.get("updatedAt") or "") > (a.get("updatedAt") or "") else (a, b)
    fn, fo = nw.get("fAt") or {}, old.get("fAt") or {}
    fields, fat = {}, {}
    for k in list(nw) + [k for k in old if k not in nw]:
        if k in DAY_META: continue
        src = old if (fo.get(k) or "") > (fn.get(k) or "") else nw
        if k in src: fields[k] = src[k]
        s = fo.get(k) if (fo.get(k) or "") > (fn.get(k) or "") else fn.get(k)
        if s: fat[k] = s
    for k, v in fo.items():
        if v and k not in fat: fat[k] = v
    removed = list(dict.fromkeys((old.get("removed") or []) + (nw.get("removed") or [])))[-100:]
    gone, have = set(removed), {m.get("id") for m in nw.get("meals") or []}
    olds = {m.get("id"): m for m in old.get("meals") or []}
    def keep_photo(m):  # eine Seite ohne Foto (z. B. gekürzt) löscht das Foto der anderen nicht
        o = olds.get(m.get("id"))
        if o and not m.get("photo") and not m.get("photos") and (o.get("photo") or o.get("photos")):
            m = {**m, **{k: o[k] for k in ("photo", "photos") if o.get(k)}}
        return m
    def pick(m):  # wie pick in der App: späterer Stempel, sonst Antwort vor offener Kopie derselben Anfrage
        o = olds.get(m.get("id"))
        if o and (o.get("at") or "") != (m.get("at") or ""): return o if (o.get("at") or "") > (m.get("at") or "") else m
        if not o or bool(o.get("pending")) == bool(m.get("pending")): return m
        p, a = (m, o) if m.get("pending") else (o, m)
        if (p.get("reqAt") or "") == (a.get("reqAt") or ""): return a
        return p if (p.get("reqAt") or "") > (a.get("reqAt") or "") else a
    meals = [keep_photo(pick(m)) for m in nw.get("meals") or []] + [m for m in old.get("meals") or [] if m.get("id") not in have]
    # feste Einträge, die die neuere Seite abgeschaltet hat (fixedOff, alt coffeeOff), bleiben weg; sonst endloser Sync
    off = set(fields.get("fixedOff") or []) | ({"coffee"} if fields.get("coffeeOff") else set())
    meals = [m for m in meals if m.get("id") not in gone and m.get("id") not in off]
    res = {**fields, "meals": meals, **({"date": nw["date"]} if nw.get("date") else {}), "updatedAt": nw.get("updatedAt")}
    if fat: res["fAt"] = fat
    if removed: res["removed"] = removed
    else: res.pop("removed", None)
    return res
