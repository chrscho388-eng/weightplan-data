"""Offene Anfragen aus der App (Schätzung, neue Rezepte und Rezeptänderungen: bei "change" das Rezept "current" nach dem Wunsch anpassen), die Claude beim Abgleich beantwortet.

python3 tools/requests.py list <ordner>
    Druckt alle offenen Anfragen als JSON und legt Fotos als <ordner>/<ref>.jpg ab (weitere als <ref>_2.jpg …, Liste in photo_files).
python3 tools/requests.py apply <antworten.json>
    Schreibt die Antworten in weightplan.json (mit updatedAt). Format:
    {"estimates": {"<tag>|<meal-id>": {"label","kcal","protein","seen","parts":[{name,grams,kcal,protein}],"nutr":{fat,carbs,sugar,fiber},"fb"}},
     "recipes": {"<plan-montag>|d<tag>:<i> oder s:<i>": {"servings","minutes","ingredients":[{amount,item,note?,have?}],"steps":[],"tip"}},
     "plans": {"<plan-montag>": {"note","days":[...],"swaps":[...]}},
     "dayreports": {"<tag>": {"summary","tip"}}  (Tagesreport: nur dieser Tag, 1–2 Sätze + 1 Tipp für morgen bzw. bei live für den Rest des Tages)
     "activities": {"<tag>|<id>": {"label","kcal","steps","note"}}  (ab 4.3: kcal = nur Mehrverbrauch über Ruhe = (MET − 1) × kg × Stunden, steps = Schritte,
     die das Handy dabei mitzählt (nur Gehen/Wandern/Laufen, sonst 0, NICHT von kcal abziehen, das macht die App), note = wichtigste Annahme)
     "ideas": {"<tag>|<id>": {"items": [3 × {"name","detail","kcal","protein","minutes","why","parts":[{t,kcal,protein}],"recipe":{…}}]}}  (ab 4.3: Rezeptvorschläge nach
     Wunsch "text", nichts aus "avoid", recipe immer vollständig im Format von "recipes")
     "reviews": {"<wochenstart>": {"summary","good":[],"notice":[],"tips":[]}}}  (Wochenanalyse: die 7 Tage ab <wochenstart> aus weightplan.json
     auswerten wie der Coach in der App: summary 2–3 Sätze, good/notice je 1–3 Punkte mit Zahlen, tips 2–3 konkrete Tipps, Deutsch, „du“)  (Planänderung nach "wish"; Rezepte gleichnamiger Gerichte bleiben erhalten;
     bei "menu_file" das Kantinen-Menü im Bild für die Bürotage auswerten, Kantinen-Gewohnheiten in profile.canteenHabits)
Danach tools/bridge.py laufen lassen, damit die claude.ai-Version die Antworten auch bekommt.
"""
import base64, json, os, shutil, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import photos
from datetime import datetime, timezone, date, timedelta

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILE = os.path.join(HERE, "weightplan.json")
now = lambda: datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def list_requests(out):
    docs = json.load(open(FILE))["docs"]
    os.makedirs(out, exist_ok=True)
    res = {"estimates": [], "recipes": [], "plans": [], "reviews": [], "dayreports": [], "qa": [], "wishes": [], "activities": [], "ideas": []}
    for k, d in docs.items():
        if k.startswith("profile/days/"):
            for w in d.get("wishes", []):  # ab 3.96: freier Änderungswunsch von Chris (day.wishes), Antwort siehe sync-ablauf.md Schritt 4
                if w.get("status") == "open":
                    res["wishes"].append({"day": k.rsplit("/", 1)[1], "id": w.get("id"), "text": w.get("text"), **({"question": w.get("reply"), "answer": w["answer"]} if w.get("answer") else {})})
            for a in d.get("activities", []):  # ab 4.3: Verbrauch einer Aktivität schätzen
                if a.get("pending"):
                    day = k.rsplit("/", 1)[1]
                    w = [(kk, v["weight"]) for kk, v in docs.items() if kk.startswith("profile/days/") and v.get("weight") and kk <= k]
                    res["activities"].append({"ref": day + "|" + a["id"], "text": a.get("request") or a.get("label"), "kg": max(w)[1] if w else (docs.get("profile") or {}).get("startWeight")})
            for g in d.get("ideas", []):  # ab 4.3: Rezeptvorschläge
                if g.get("status") == "open":
                    day = k.rsplit("/", 1)[1]; frm = (date.fromisoformat(day) - timedelta(days=14)).isoformat()
                    avoid = sorted({m.get("name") for kk, p in docs.items() if kk.startswith("profile/plans/") and not p.get("deleted") for x in p.get("days", []) if x.get("date", "") >= frm for m in x.get("meals", []) if m.get("cook") and m.get("name")})
                    res["ideas"].append({"ref": day + "|" + g["id"], "text": g.get("text"), "avoid": avoid})
            for m in d.get("meals", []):  # ab 3.95: Antwort von Chris auf eine Rückfrage der QS (meal.qa), bearbeitet der QS-Thread
                qa = m.get("qa") or {}
                if qa.get("q") and qa.get("answer"):
                    res["qa"].append({"day": k.rsplit("/", 1)[1], "id": m.get("id"), "label": m.get("label"), "q": qa["q"], "answer": qa["answer"]})
            if d.get("reviewRequested"):  # Wochenanalyse für die Woche, die an diesem Tag beginnt
                res["reviews"].append({"ref": k.rsplit("/", 1)[1], "days": 7})
            if d.get("interimReviewRequested"):  # Zwischen-Review: Tage seit dem letzten Wiegetag bis zum Vortag, Gewicht dieses Tages als Endwert
                ref = k.rsplit("/", 1)[1]
                wd = (docs.get("profile") or {}).get("weighDay", 1)
                rd = date.fromisoformat(ref)
                res["reviews"].append({"ref": ref, "interim": True, "from": (rd - timedelta(days=(rd.weekday() - wd) % 7)).isoformat(), "weight": d.get("weight")})
            if d.get("dayReportRequested"):  # Tagesreport: nur dieser Tag (live = Zwischenstand des laufenden Tages)
                res["dayreports"].append({"ref": k.rsplit("/", 1)[1], "live": bool((d.get("dayReport") or {}).get("live"))})
            for m in d.get("meals", []):
                if m.get("pending"):
                    ref = k.rsplit("/", 1)[1] + "|" + m["id"]
                    item = {"ref": ref, "text": m.get("request") or m.get("label", "")}
                    # mehrere Fotos (z. B. Gericht und Nährwerttabelle): photos[], sonst photo
                    # inline (data:) oder Verweis auf photos/<id>.jpg
                    pics = [x for x in (m.get("photos") or [m.get("photo", "")]) if str(x).startswith("data:image") or photos.file_for(x)]
                    for i, pic in enumerate(pics):
                        p = os.path.join(out, ref.replace("|", "_") + (f"_{i + 1}" if i else "") + ".jpg")
                        if pic.startswith("data:image"): open(p, "wb").write(base64.b64decode(pic.split(",", 1)[1]))
                        else: shutil.copy(photos.file_for(pic), p)
                        item.setdefault("photo_files", []).append(p)
                    if pics: item["photo_file"] = item["photo_files"][0]
                    res["estimates"].append(item)
        if k.startswith("profile/plans/"):
            mon = k.rsplit("/", 1)[1]
            if d.get("planChange"):
                cur = {kk: d.get(kk) for kk in ("note", "days", "swaps") if d.get(kk) is not None}
                item = {"ref": mon, "wish": d["planChange"], "current": cur}
                cm = d.get("canteenMenu", "")
                if cm.startswith("data:image") or photos.file_for(cm):  # Kantinen-Menü der Woche als Bild
                    p = os.path.join(out, mon + "_kantine.jpg")
                    if cm.startswith("data:image"): open(p, "wb").write(base64.b64decode(cm.split(",", 1)[1]))
                    else: shutil.copy(photos.file_for(cm), p)
                    item["menu_file"] = p
                res["plans"].append(item)
            for di, day in enumerate(d.get("days", [])):
                for mi, m in enumerate(day.get("meals", [])):
                    if (m.get("recipeRequested") and not m.get("recipe")) or m.get("recipeChange"):
                        res["recipes"].append({"ref": f"{mon}|d{di}:{mi}", "name": m.get("name"), "detail": m.get("detail"), "kcal": m.get("kcal"), "protein": m.get("protein"), "change": m.get("recipeChange"), "current": m.get("recipe") if m.get("recipeChange") else None})
            for si, m in enumerate(d.get("swaps", [])):
                if (m.get("recipeRequested") and not m.get("recipe")) or m.get("recipeChange"):
                    res["recipes"].append({"ref": f"{mon}|s:{si}", "name": m.get("name"), "detail": m.get("detail"), "kcal": m.get("kcal"), "protein": m.get("protein"), "change": m.get("recipeChange"), "current": m.get("recipe") if m.get("recipeChange") else None})
    print(json.dumps(res, ensure_ascii=False, indent=1))


def apply(path):
    ans = json.load(open(path))
    f = json.load(open(FILE)); docs = f["docs"]; t = now()
    before = json.loads(json.dumps(docs))  # für die Stempel je Mahlzeit/Feld (photos.stamp_day)
    for ref, e in ans.get("estimates", {}).items():
        day, mid = ref.split("|")
        d = docs.get("profile/days/" + day)
        for m in (d or {}).get("meals", []):
            if m.get("id") == mid and m.get("pending"):
                m.update(label=e["label"], kcal=round(e["kcal"]), protein=round(e["protein"]))
                if e.get("seen"): m["seen"] = e["seen"]
                if e.get("parts"): m["parts"] = e["parts"]
                if e.get("nutr"): m["nutr"] = {k: round(e["nutr"][k]) for k in ("fat", "carbs", "sugar", "fiber") if e["nutr"].get(k) is not None}
                if e.get("fb"): m["fb"] = str(e["fb"])[:400]
                if m.get("request"): m["said"] = m["request"][:800]  # ab 4.3: Chris' Text bleibt am Eintrag (für die QS)
                m.pop("pending", None); m.pop("request", None); m.pop("photos", None)  # erstes Foto bleibt als photo
                d["updatedAt"] = t
    for ref, r in ans.get("recipes", {}).items():
        mon, pos = ref.split("|")
        p = docs.get("profile/plans/" + mon)
        if not p: continue
        if pos.startswith("s:"):
            m = p["swaps"][int(pos[2:])]
        else:
            di, mi = pos[1:].split(":"); m = p["days"][int(di)]["meals"][int(mi)]
        r = dict(r); meal = r.pop("meal", None) or {}  # bei Rezeptänderung: Titel, Zutatenzeile und Werte mitziehen
        if meal.get("detail") and meal["detail"] != m.get("detail"): m.pop("parts", None)  # alte kcal je Zutat passen nicht mehr
        for k in ("name", "detail", "kcal", "protein", "parts"):
            if meal.get(k) not in (None, ""): m[k] = round(meal[k]) if k in ("kcal", "protein") else meal[k]
        m["recipe"] = r; m.pop("recipeRequested", None); m.pop("recipeChange", None); p["updatedAt"] = t
    for ref, e in ans.get("activities", {}).items():
        day, aid = ref.split("|")
        d = docs.get("profile/days/" + day)
        for a in (d or {}).get("activities", []):
            if a.get("id") == aid and a.get("pending"):
                a.update(label=str(e.get("label") or a["label"])[:120], kcal=round(e["kcal"]), steps=round(e.get("steps") or 0), note=str(e.get("note") or "").rstrip(".")[:300], said=a.get("request") or "", est=True)
                for x in ("pending", "request", "reqAt"): a.pop(x, None)
                d["updatedAt"] = t
    for ref, e in ans.get("ideas", {}).items():
        day, gid = ref.split("|")
        d = docs.get("profile/days/" + day)
        for g in (d or {}).get("ideas", []):
            if g.get("id") == gid and g.get("status") == "open":
                g["items"] = [{"name": x["name"], "detail": x.get("detail", ""), "kcal": round(x["kcal"]), "protein": round(x["protein"]), "minutes": round(x.get("minutes") or 0), "why": x.get("why", ""), "parts": x.get("parts", []), **({"recipe": x["recipe"]} if x.get("recipe") else {})} for x in e["items"][:5]]
                g["status"] = "done"; d["updatedAt"] = t
    for day, rv in ans.get("dayreports", {}).items():
        d = docs.get("profile/days/" + day)
        if d is None: continue
        live = day >= datetime.now().date().isoformat()
        d["dayReport"] = {"summary": str(rv.get("summary", ""))[:600], "tip": str(rv.get("tip", ""))[:400], "at": t, **({"live": True} if live else {})}
        d.pop("dayReportRequested", None); d["updatedAt"] = t
    for day, rv in ans.get("reviews", {}).items():
        d = docs.get("profile/days/" + day)
        if d is None: continue
        fld = "interimReview" if d.get("interimReviewRequested") or d.get("interim") and not d.get("reviewRequested") else "review"
        d[fld] = {"summary": rv.get("summary", ""), "good": rv.get("good", []), "notice": rv.get("notice", []), "tips": rv.get("tips", []), "at": t}
        d.pop(fld + "Requested", None); d["updatedAt"] = t
    for mon, np in ans.get("plans", {}).items():
        p = docs.get("profile/plans/" + mon) or {}
        known = {m.get("name"): m["recipe"] for m in [x for d in p.get("days", []) for x in d.get("meals", [])] + p.get("swaps", []) if m.get("recipe")}
        for m in [x for d in np.get("days", []) for x in d.get("meals", [])] + np.get("swaps", []):
            if not m.get("recipe") and m.get("name") in known: m["recipe"] = known[m["name"]]
        wish = p.get("planChange")
        p = {**{k: v for k, v in p.items() if k not in ("days", "swaps", "note", "planChange")}, **np, "updatedAt": t}
        if wish: p["lastWish"] = wish[:300]
        docs["profile/plans/" + mon] = p
    f["updatedAt"] = t
    for k, d in docs.items():
        if k.startswith("profile/days/"): photos.stamp_day(before.get(k), d, t)
    json.dump(f, open(FILE, "w"), ensure_ascii=False, indent=1)
    print("ok")


if __name__ == "__main__":
    (list_requests if sys.argv[1] == "list" else apply)(sys.argv[2])
