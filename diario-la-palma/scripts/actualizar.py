#!/usr/bin/env python3
"""Actualiza data/viaje.json con las actividades públicas de Komoot.

Uso:
    python3 scripts/actualizar.py              # descarga de Komoot y regenera
    python3 scripts/actualizar.py --raw DIR    # usa ficheros ya descargados
                                               # (tour_<id>.json, images_<id>.json)

Solo usa la biblioteca estándar de Python. La configuración está en config.json.
Si Komoot falla, conserva los días que ya había: nunca borra datos.
"""
import argparse
import base64
import json
import math
import os
import re
import sys
import time
import urllib.parse
import urllib.request

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
CONFIG = os.path.join(RAIZ, "config.json")
SALIDA = os.path.join(RAIZ, "data", "viaje.json")
INDEX = os.path.join(RAIZ, "index.html")
IMAGEN_REDES = os.path.join(RAIZ, "portada-redes.jpg")
API = "https://api.komoot.de/v007"
UA = "Mozilla/5.0 (diario-de-viaje; actualizacion automatica)"


AUTH = None  # cabecera Authorization si se ha iniciado sesión en Komoot


def basica(usuario, clave):
    return "Basic " + base64.b64encode(f"{usuario}:{clave}".encode()).decode()


def iniciar_sesion():
    """Inicia sesión con KOMOOT_EMAIL y KOMOOT_PASSWORD (secretos de GitHub).

    Devuelve True si lo consigue. Nunca imprime el correo ni la contraseña.
    """
    global AUTH
    email, clave = os.environ.get("KOMOOT_EMAIL", "").strip(), os.environ.get("KOMOOT_PASSWORD", "")
    if not email or not clave:
        print("Sin credenciales de Komoot: modo anónimo.")
        return False
    try:
        req = urllib.request.Request(
            f"https://api.komoot.de/v006/account/email/{urllib.parse.quote(email)}/",
            headers={"User-Agent": UA, "Accept": "application/json", "Authorization": basica(email, clave)})
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode("utf-8"))
        AUTH = basica(d["username"], d["password"])  # usuario + token de sesión
        print("Sesión iniciada en Komoot.")
        return True
    except Exception as e:  # noqa: BLE001
        msg = f"HTTP {e.code}" if hasattr(e, "code") else type(e).__name__
        print(f"No se pudo iniciar sesión en Komoot ({msg}): modo anónimo.", file=sys.stderr)
        return False


def bajar(url, intentos=3, con_sesion=True):
    for n in range(intentos):
        try:
            cab = {"User-Agent": UA, "Accept": "application/hal+json, application/json, text/html"}
            if con_sesion and AUTH and url.startswith("https://api.komoot.de/"):
                cab["Authorization"] = AUTH
            req = urllib.request.Request(url, headers=cab)
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8")
        except Exception as e:  # noqa: BLE001
            if n == intentos - 1:
                raise
            print(f"  reintento {url}: {e}", file=sys.stderr)
            time.sleep(2 * (n + 1))


def ids_del_perfil(usuario):
    """IDs de actividades públicas: API de lista (si responde) y página del perfil."""
    ids = []
    # Komoot solo da la lista de otro usuario si se piden las públicas (status=public).
    # Se prueba primero sin sesión y después con ella.
    base = f"{API}/users/{usuario}/tours/?type=tour_recorded&status=public&sort_field=date&sort_direction=desc&limit=50"
    for con_sesion in (False, True):
        try:
            url, encontrados = base, []
            for _ in range(20):
                d = json.loads(bajar(url, 2, con_sesion))
                encontrados += [str(t["id"]) for t in d.get("_embedded", {}).get("tours", [])]
                url = d.get("_links", {}).get("next", {}).get("href")
                if not url:
                    break
            ids += encontrados
            print(f"Lista de actividades: {len(encontrados)} encontradas.")
            break
        except Exception as e:  # noqa: BLE001
            print(f"Lista por API no disponible ({'con' if con_sesion else 'sin'} sesión: {e}).", file=sys.stderr)
    try:
        html = bajar(f"https://www.komoot.com/user/{usuario}/activities")
        ids += re.findall(r"/tour/(\d{6,})", html)
    except Exception as e:  # noqa: BLE001
        print(f"No pude leer la página del perfil: {e}", file=sys.stderr)
    return list(dict.fromkeys(ids))


def fotos_de(tid):
    """Todas las fotos de una actividad, sin repetir.

    Komoot no siempre respeta la paginación (a veces devuelve la misma página),
    así que se prueban dos listados y varias formas de pedir páginas, se quitan
    las repetidas y se para al tener el total o cuando ya no salen fotos nuevas.
    """
    vistas, total = {}, None
    for listado in ("images", "cover_images"):
        sin_novedad = 0
        for pagina in range(60):  # tope de seguridad
            nuevas = 0
            for url in (f"{API}/tours/{tid}/{listado}/?page={pagina}&limit=50",
                        f"{API}/tours/{tid}/{listado}/?page={pagina}&limit=5"):
                try:
                    d = json.loads(bajar(url, 2))
                except Exception as e:  # noqa: BLE001
                    print(f"  fotos {url}: {e}", file=sys.stderr)
                    continue
                total = d.get("page", {}).get("totalElements", total)
                for f in d.get("_embedded", {}).get("items", []):
                    if f["id"] not in vistas:
                        vistas[f["id"]] = f
                        nuevas += 1
            if total is not None and len(vistas) >= total:
                break
            sin_novedad = 0 if nuevas else sin_novedad + 1
            if sin_novedad >= 2:
                break
        if total is not None and len(vistas) >= total:
            break
    print(f"  fotos {tid}: {len(vistas)} de {total if total is not None else '?'}")
    return sorted(vistas.values(), key=lambda f: f["cover"] if isinstance(f.get("cover"), int) else 10**6)


def simplificar(puntos, maximo):
    if len(puntos) <= maximo:
        return puntos
    paso = (len(puntos) - 1) / (maximo - 1)
    return [puntos[round(i * paso)] for i in range(maximo)]


def distancia_m(a, b):
    r = 6371000
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dp, dl = p2 - p1, math.radians(b["lng"] - a["lng"])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def preparar(tour, fotos, cfg):
    coords = tour.get("_embedded", {}).get("coordinates", {}).get("items", [])
    # Perfil de altitud: distancia acumulada (km) y altitud (m)
    perfil, acum = [], 0.0
    for i, c in enumerate(coords):
        if i:
            acum += distancia_m(coords[i - 1], c)
        perfil.append([round(acum / 1000, 3), round(c.get("alt", 0))])
    ruta = simplificar([[round(c["lat"], 5), round(c["lng"], 5)] for c in coords], cfg.get("puntos_mapa", 600))
    perfil = simplificar(perfil, cfg.get("puntos_perfil", 300))
    alts = [c.get("alt", 0) for c in coords] or [0]
    return {
        "id": str(tour["id"]),
        "titulo": tour.get("name", ""),
        "texto": tour.get("description", "") or "",
        "fecha": tour.get("date"),
        "deporte": tour.get("sport"),
        "distancia_km": round(tour.get("distance", 0) / 1000, 2),
        "tiempo_total_s": tour.get("duration", 0),
        "tiempo_movimiento_s": tour.get("time_in_motion", 0),
        "desnivel_pos_m": round(tour.get("elevation_up", 0)),
        "desnivel_neg_m": round(tour.get("elevation_down", 0)),
        "alt_max_m": round(max(alts)),
        "alt_min_m": round(min(alts)),
        "enlace": f"https://www.komoot.com/es-es/tour/{tour['id']}",
        "ruta": ruta,
        "perfil": perfil,
        "fotos": [
            {
                "url": f["src"].split("?")[0],
                "lat": f.get("location", {}).get("lat"),
                "lng": f.get("location", {}).get("lng"),
                "ancho": f.get("width_px"),
                "alto": f.get("height_px"),
            }
            for f in {f["src"].split("?")[0]: f for f in fotos}.values()  # sin repetidas
        ],
    }


def corregir(dia, corr):
    """Aplica una corrección manual de config.json["correcciones"] a un día recién leído de Komoot.

    - ida_y_vuelta: la grabación solo tiene la ida; se completa la vuelta por el mismo
      camino (doble distancia, mismo desnivel a la vuelta y el perfil reflejado).
    - Cualquier otro campo del día (p. ej. tiempo_movimiento_s) se sustituye tal cual.
    """
    if not corr or dia.get("corregido"):
        return dia
    corr = dict(corr)
    if corr.pop("ida_y_vuelta", False):
        total = dia["distancia_km"]
        sube = dia["desnivel_pos_m"] + dia["desnivel_neg_m"]
        dia["distancia_km"] = round(total * 2, 2)
        dia["desnivel_pos_m"] = dia["desnivel_neg_m"] = sube
        p = dia["perfil"]
        fin = p[-1][0] if p else 0
        dia["perfil"] = p + [[round(2 * fin - km, 3), alt] for km, alt in reversed(p[:-1])]
    corr.pop("nota", None)
    dia.update(corr)
    dia["corregido"] = True
    return dia


def miles(n):
    return f"{n:,.0f}".replace(",", ".")


def actualizar_redes(salida, cfg, descargar=True):
    """Pone al día lo que muestran las redes al compartir el enlace.

    Las redes no ejecutan JavaScript: leen las etiquetas <meta> del HTML.
    Se reescribe el bloque entre REDES:INICIO y REDES:FIN de index.html y se
    descarga una foto del viaje como portada-redes.jpg (1200x630).
    """
    dias = salida["dias"]
    if not dias:
        return
    url_web = cfg.get("url_web", "").rstrip("/") + "/"
    km = sum(d["distancia_km"] for d in dias)
    desnivel = sum(d["desnivel_pos_m"] for d in dias)
    n_fotos = sum(len(d["fotos"]) for d in dias)
    titulo = f"{salida['titulo']} · Diario de viaje"
    desc = (f"{len(dias)} {'etapa' if len(dias) == 1 else 'etapas'}, {miles(km)} km y "
            f"{miles(desnivel)} m de desnivel en bici por La Palma. "
            f"Mapas, {n_fotos} fotos y el relato de cada día.")

    # Foto: la elegida en config (id de foto) o la primera horizontal del último día
    elegida = None
    fotos = [f for d in reversed(dias) for f in d["fotos"]]
    if cfg.get("foto_redes"):
        elegida = next((f for f in fotos if str(cfg["foto_redes"]) in f["url"]), None)
    elegida = elegida or next((f for f in fotos if (f.get("ancho") or 0) >= (f.get("alto") or 0)), None)
    if cfg.get("imagen_redes_fija"):
        elegida = None  # portada-redes.jpg es fija: no se toca
    if descargar and elegida:
        try:
            req = urllib.request.Request(f"{elegida['url']}?width=1200&height=630&crop=true", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                datos = r.read()
            if len(datos) > 5000:
                viejo = open(IMAGEN_REDES, "rb").read() if os.path.exists(IMAGEN_REDES) else b""
                if datos != viejo:
                    open(IMAGEN_REDES, "wb").write(datos)
                    print("Imagen para redes actualizada.")
        except Exception as e:  # noqa: BLE001
            print(f"No pude descargar la imagen para redes: {e}", file=sys.stderr)

    a = lambda t: t.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")  # noqa: E731
    img = url_web + "portada-redes.jpg"
    bloque = f"""<!-- REDES:INICIO (lo actualiza scripts/actualizar.py) -->
<meta name="description" content="{a(desc)}">
<meta property="og:type" content="website">
<meta property="og:locale" content="es_ES">
<meta property="og:site_name" content="Diario de viaje">
<meta property="og:title" content="{a(titulo)}">
<meta property="og:description" content="{a(desc)}">
<meta property="og:url" content="{a(url_web)}">
<meta property="og:image" content="{a(img)}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="Foto de la vuelta a La Palma en bici">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{a(titulo)}">
<meta name="twitter:description" content="{a(desc)}">
<meta name="twitter:image" content="{a(img)}">
<!-- REDES:FIN -->"""
    html = open(INDEX, encoding="utf-8").read()
    nuevo = re.sub(r"<!-- REDES:INICIO.*?<!-- REDES:FIN -->", lambda m: bloque, html, flags=re.S)
    if nuevo != html:
        open(INDEX, "w", encoding="utf-8").write(nuevo)
        print("Etiquetas para redes actualizadas.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", help="carpeta con tour_<id>.json e images_<id>.json ya descargados")
    args = ap.parse_args()
    cfg = json.load(open(CONFIG, encoding="utf-8"))
    filtro = re.compile(cfg["filtro_titulo"], re.I)

    previo = {}
    if os.path.exists(SALIDA):
        for d in json.load(open(SALIDA, encoding="utf-8")).get("dias", []):
            previo[d["id"]] = d

    if not args.raw:
        iniciar_sesion()

    if args.raw:
        ids = [re.match(r"tour_(\d+)\.json", f).group(1) for f in os.listdir(args.raw) if f.startswith("tour_")]
    else:
        ids = ids_del_perfil(cfg["usuario"])
    ids = list(dict.fromkeys(ids + [str(i) for i in cfg.get("ids_extra", [])] + list(previo)))
    excluir = {str(i) for i in cfg.get("ids_excluir", [])}

    dias = dict(previo)
    for tid in ids:
        if tid in excluir:
            dias.pop(tid, None)
            continue
        try:
            if args.raw:
                tour = json.load(open(os.path.join(args.raw, f"tour_{tid}.json"), encoding="utf-8"))
                fp = os.path.join(args.raw, f"images_{tid}.json")
                fotos = json.load(open(fp, encoding="utf-8")) if os.path.exists(fp) else []
            else:
                tour = json.loads(bajar(f"{API}/tours/{tid}?_embedded=coordinates&format=coordinate_array"))
                if not filtro.search(tour.get("name", "")) and tid not in map(str, cfg.get("ids_extra", [])):
                    continue
                fotos = fotos_de(tid)
            if not filtro.search(tour.get("name", "")) and tid not in map(str, cfg.get("ids_extra", [])):
                continue
            dias[tid] = corregir(preparar(tour, fotos, cfg), cfg.get("correcciones", {}).get(tid))
            print(f"OK {tid}: {tour.get('name')} ({len(fotos)} fotos)")
        except Exception as e:  # noqa: BLE001
            print(f"ERROR {tid}: {e} (se conserva lo anterior)", file=sys.stderr)

    lista = sorted(dias.values(), key=lambda d: d["fecha"] or "")
    salida = {
        "titulo": cfg["titulo"],
        "subtitulo": cfg.get("subtitulo", ""),
        "perfil_komoot": f"https://www.komoot.com/es-es/user/{cfg['usuario']}",
        "actualizado": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "dias": lista,
    }
    actualizar_redes(salida, cfg, descargar=not args.raw)
    nuevo = json.dumps(salida, ensure_ascii=False, separators=(",", ":"))
    viejo = open(SALIDA, encoding="utf-8").read() if os.path.exists(SALIDA) else ""
    # No reescribir si solo cambia la fecha de actualización (evita commits vacíos)
    if re.sub(r'"actualizado":"[^"]*"', "", nuevo) == re.sub(r'"actualizado":"[^"]*"', "", viejo):
        print("Sin cambios.")
        return
    with open(SALIDA, "w", encoding="utf-8") as f:
        f.write(nuevo)
    print(f"Guardado {SALIDA}: {len(lista)} días.")


if __name__ == "__main__":
    main()
