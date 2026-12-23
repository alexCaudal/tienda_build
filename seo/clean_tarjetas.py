"""Clean the OCR'd card catalog (productos_plantilla.csv): one row per consumer credit-card product.
Usage: python3 -I clean_tarjetas.py <in.csv> <out.csv>"""
import csv, re, sys, unicodedata

def fold(s):
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()

def slugify(s):
    return re.sub(r"[^a-z0-9]+", "-", fold(s)).strip("-")

STOP = {"de", "del", "la", "las", "el", "los", "y", "e", "a", "en", "para", "con", "por"}
UPPER = {"bbva", "hsbc", "cmv", "cpm", "unam", "bcp", "abc", "tt", "pm"}
FIX = {"didi": "DiDi", "rappicard": "RappiCard", "kapcard": "KapCard", "sitespay": "SitesPay", "clikstore": "ClikStore",
       "ttblues": "TT Blues", "uala": "Ualá", "ualá": "Ualá", "aeromexico": "Aeroméxico", "sams": "Sam's", "teleton": "Teletón",
       "dpcard": "DPCard", "ydpay": "YDPay", "fincash": "FinCash", "sicard": "SiCard", "abcredit": "ABCredit", "itau": "Itaú",
       "cinepolis": "Cinépolis", "cinépolis": "Cinépolis", "credi-usastores": "Credi-UsaStores", "soli-tarjeta": "Soli-Tarjeta",
       "clasica": "Clásica", "basica": "Básica", "credito": "Crédito", "medico": "Médico", "optima": "Óptima", "fundacion": "Fundación",
       "konfio": "Konfío", "super": "Súper", "nu": "Nu", "c&a": "C&A", "t.t.": "T.T.", "t.t": "T.T.", "cellpay": "CellPay", "usastores": "UsaStores"}

def title(s):
    words = re.split(r"(\s+)", s.strip().lower())
    out, first = [], True
    for w in words:
        if not w.strip():
            out.append(" "); continue
        key = w.strip(".,")
        if key in FIX:
            t = FIX[key]
        elif key in UPPER:
            t = key.upper()
        elif key in STOP and not first:
            t = key
        else:
            t = w[:1].upper() + w[1:]
        out.append(t); first = False
    return re.sub(r"\s+", " ", "".join(out)).strip()

# brand per legal entity (prefix of the folded razón social)
BRAND = [("american express", "American Express"), ("sears", "Sears"), ("klar technologies", "Klar"), ("klar ", "Klar"),
         ("sanborn", "Sanborns"), ("bradescard", "Bradescard"), ("coppel", "Coppel"), ("liverpool", "Liverpool"),
         ("distribuidora liverpool", "Liverpool"), ("cellpay", "CellPay"), ("el palacio de hierro", "Palacio de Hierro"),
         ("suburbia", "Suburbia"), ("unitron", "NovaCard"), ("elektra", "Crédito Elektra"), ("mavi", "Mavi"),
         ("sofom inbursa", "Inbursa"), ("banco nacional de mexico", "Banamex"), ("banco santander", "Santander"),
         ("santander consumo", "Santander"), ("hsbc", "HSBC"), ("banca afirme", "Afirme"), ("banco mercantil del norte", "Banorte"),
         ("bondefi", "Ethos (Bondefi)"), ("kptl", "KPTL Bank"), ("openbank", "Openbank"), ("red amigo dal", "Konfío"),
         ("taveron", "Taveron"), ("banco invex", "Invex"), ("banco plata", "Plata"), ("banco regional", "Banregio"),
         ("caja popular mexicana", "Caja Popular Mexicana"), ("crediclub", "Crediclub"), ("grupo kelq", "Dinercap (Grupo Kelq)"),
         ("hey banco", "Hey Banco"), ("bbva", "BBVA"), ("banca mifel", "Mifel"), ("banco azteca", "Banco Azteca"),
         ("banco nacional del ejercito", "Banjercito"), ("banco del bajio", "BanBajío"), ("concreec", "Concreec"),
         ("corporacion nomi fin", "Nomi Fin"), ("financiera fortaleza", "Sufinc"), ("mi stori", "Stori"), ("probenso", "Probenso"),
         ("revolut", "Revolut"), ("uala", "Ualá"), ("apjusto", "Covalto"), ("bcp capital", "BCP"), ("bancoppel", "BanCoppel"),
         ("caja morelia valladolid", "Caja Morelia Valladolid"), ("caja solidaria la huerta", "Caja Solidaria La Huerta"),
         ("capital affairs", "Dey"), ("compromiso que suma valor", "UsaStores"), ("convenia", "Convenia"),
         ("coopdesarrollo", "CoopDesarrollo"), ("credito especializado standar", "ClikStore"), ("credito imperial", "Crédito Imperial"),
         ("demoficracia", "Coztyc"), ("elaworld", "Elaworld"), ("endless money", "Centum"), ("financiera cr capital", "Mendel"),
         ("financiera cuallix", "Cuallix"), ("financiera sustentable", "Financiera Sustentable"), ("furaha", "YDPay"),
         ("futuro abc", "DPCard"), ("jvs mexico", "JVS México"), ("millenials innovations", "KapCard"),
         ("nu mexico financiera", "Nu"), ("nubank", "Nu"), ("opcion a tu medida", "Opción Crédito"),
         ("oportunidades misofu", "Misofu"), ("progreso economico eleva", "FinCash"), ("regigold", "DiDi Card"),
         ("scotiabank", "Scotiabank"), ("servicios financieros soriana", "Falabella Soriana"), ("sitescapital", "SitesPay"),
         ("solucion eficaz", "Eficaz"), ("t.t. blues", "TT Blues"), ("terra servicios", "Terra")]

DEPT = {"Sears", "Sanborns", "Bradescard", "Coppel", "Liverpool", "Palacio de Hierro", "Suburbia", "Crédito Elektra", "Mavi", "CellPay"}

EXCLUDE = [("empresarial", "для бизнеса"), ("corporativa", "корпоративная"), ("business", "для бизнеса"), ("pfae", "для бизнеса (PFAE)"),
           (r"\bpm\b", "для юрлиц (PM)"), ("pyme", "для бизнеса"), ("negocios", "для бизнеса"), ("empresario", "для бизнеса"), ("reestructura", "реструктуризация долга, не карта"),
           ("servicios electronicos", "не карта"), ("aumento de limite", "не карта"), ("super agro", "агро-кредит для бизнеса"),
           ("cuenta corriente", "название договора, не продукт"), ("prestacion de servicios bancarios", "название договора, не продукт"),
           ("nuevas tarjetas", "общее название"), (r"^tarjetas de credito banorte$", "общее название"),
           ("walmart inbursa sams club e inbursa bodega aurrera", "общее название")]
EXCLUDE_BRAND = {"Konfío": "карты для бизнеса", "Covalto": "карты для бизнеса", "NovaCard": "бывший клиент Caudal — решение за Алексом",
                 "BanCoppel": "в каталоге только реструктуризация"}

def figura_fix(brand, fig):
    if brand == "Banamex":
        return "Banco"
    if "no regulada" in fig.lower():
        return "Empresa comercial (contratos en PROFECO)"
    return {"SOFOM ENR": "SOFOM, E.N.R.", "SOFOM ER": "SOFOM, E.R.", "SOFIPO": "Sociedad financiera popular", "SOCAP": "Cooperativa de ahorro y préstamo"}.get(fig, fig)

def tipo_for(brand, name):
    f = fold(name)
    if brand in DEPT:
        return "departamental"
    if "garantizada" in f:
        return "garantizada"
    if re.search(r"basica|construye", f):
        return "basica"
    if re.search(r"platinum|black|infinite|world elite|elevate|ascend|horizon|beyond|prestige|conquista", f):
        return "premium"
    if re.search(r"\boro\b|gold|dorada", f):
        return "oro"
    if re.search(r"aeromexico|costco|home depot|walmart|aurrera|sam'?s|telcel|naturgy|cinepolis|uber|rappi|didi|unam|teleton|la comer|falabella|usastores|clikstore", f):
        return "marca_compartida"
    return "clasica"

def clean_product(raw, brand):
    s = raw.strip()
    s = re.sub(r"(?i)\s+antes\s+.*$", "", s)
    s = re.sub(r"(?i)^contrato( de)?\s+", "", s)
    s = re.sub(r"(?i)^tarjetas?\s+de\s+cr[ée]dito\s*", "", s)
    s = re.sub(r"(?i)^de\s+cr[ée]dito\s*", "", s)
    s = re.sub(r"(?i)^tarjeta\s+", "", s)
    s = re.sub(r"(?i)^(tdc|m[uú]ltiple|denominada)\s+", "", s)
    s = re.sub(r"(?i)\s+denominada\b", "", s)
    s = re.sub(r"(?i)\s+tarjeta\s+de\s+cr[ée]dito$", "", s)
    s = re.sub(r"(?i)^cr[ée]dito\s+soli", "Soli", s)
    s = re.sub(r"(?i)^garantizada\s+(.+)$", r"\1 Garantizada", s)
    s = re.sub(r"\s*-\s*", " ", s).strip(" -|")
    return title(s) if s else ""

def main(src, dst):
    rows = list(csv.DictReader(open(src, encoding="utf-8")))
    out, seen = [], set()
    for r in rows:
        rs = r["emisor_razon_social"].strip()
        fr = fold(rs)
        brand = next((b for p, b in BRAND if fr.startswith(p)), title(re.split(r",", rs)[0]))
        parts = [p.strip() for p in (r["producto"] or "").split("|") if p.strip()] or [r["emisor_nombre"]]
        for p in parts:
            name = clean_product(p, brand)
            fname = fold(name)
            motivo = next((m for pat, m in EXCLUDE if re.search(pat, fold(p))), "") or EXCLUDE_BRAND.get(brand, "")
            if fr.startswith("klar s.a."):
                motivo = motivo or "старое юрлицо Klar; карту выпускает Klar Technologies (SFP) — дубль"
            if brand == "Nu" and fr.startswith("nu mexico financiera"):
                motivo = motivo or "старое юрлицо Nu (SOFIPO); Nu теперь банк — дубль"
            short = brand.split(" (")[0]
            fb, fn = fold(short).split(" ")[0], fname.split(" ")[0] if fname else ""
            has_brand = bool(fname) and (fb in fname or fn.startswith(fb[:5]) or fb.startswith(fn[:5]))
            if brand in DEPT:
                display = {"Crédito Elektra": "Crédito Elektra", "CellPay": "CellPay", "Palacio de Hierro": "Tarjeta Palacio de Hierro"}.get(brand)
                if not display:
                    display = f"Tarjeta {name}" if brand == "Bradescard" and name else f"Tarjeta {short}"
                    if brand == "Bradescard" and fold(name) == "suburbia":
                        display = "Tarjeta Suburbia (Bradescard)"
            elif brand == "American Express":
                display = "Tarjetas American Express"
            elif fold(name) in {"rappicard"}:
                display = "RappiCard"
            elif brand == "Openbank" and fold(name) == "open":
                display = "Openbank Open"
            elif brand == "Klar" and not fold(rs).startswith("klar s.a.") and fold(name) in {"", "tarjeta de credito", "credito"}:
                display = "Klar"
            elif not name or fold(name) in {"tarjeta", "credito", "tarjeta de credito"} or re.fullmatch(r"tarjeta de credito " + re.escape(fold(short)), fname):
                display = f"Tarjeta de crédito {short}"
            else:
                display = name if has_brand else f"{short} {name}"
            key = (fold(brand), fold(display))
            prev = next((o for o in out if (fold(o["emisor_nombre"]), fold(o["producto"])) == key), None)
            if prev:
                if prev["incluir"] == "no" and not motivo:
                    out.remove(prev)
                else:
                    continue
            out.append({
                "incluir": "no" if motivo else "sí", "motivo": motivo, "emisor_razon_social": rs, "emisor_slug": slugify(brand.split(" (")[0]),
                "emisor_nombre": brand, "producto": display, "slug": slugify(display), "figura": figura_fix(brand, r["figura"]),
                "tipo": tipo_for(brand, display), "segmentos": "", "cat_promedio_pct": "", "tasa_anual_pct": "", "anualidad_mxn": "",
                "ingreso_minimo_mxn": "", "edad_minima": "", "requiere_buro": "", "red": "", "beneficios": "", "url_producto": "",
                "fecha_verificacion": "", "afiliado": ""})
    for o in out:
        if o["incluir"] == "sí" and o["producto"] in (f'Tarjeta de crédito {o["emisor_nombre"].split(" (")[0]}', "Santander"):
            others = [x for x in out if x is not o and x["emisor_nombre"] == o["emisor_nombre"] and x["incluir"] == "sí"]
            if others:
                o["incluir"], o["motivo"] = "no", "общее название договора; у эмитента есть конкретные карты"
    for o in out:
        o["tipo"] = tipo_for(o["emisor_nombre"], o["producto"])
        o["slug"] = slugify(o["producto"])
    # unique slugs
    cnt = {}
    for o in out:
        cnt[o["slug"]] = cnt.get(o["slug"], 0) + 1
    for o in out:
        if cnt[o["slug"]] > 1:
            o["slug"] = f'{o["emisor_slug"]}-{o["slug"]}' if not o["slug"].startswith(o["emisor_slug"]) else o["slug"] + "-" + slugify(o["figura"])[:12]
    out.sort(key=lambda o: (o["incluir"] != "sí", o["emisor_nombre"].lower(), o["producto"].lower()))
    with open(dst, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0].keys()))
        w.writeheader(); w.writerows(out)
    inc = [o for o in out if o["incluir"] == "sí"]
    print(f"{len(rows)} строк на входе → {len(out)} продуктов, из них {len(inc)} потребительских карт, {len(out) - len(inc)} исключено")
    from collections import Counter
    print("типы:", dict(Counter(o["tipo"] for o in inc)))
    print("эмитентов:", len({o["emisor_nombre"] for o in inc}))

if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
