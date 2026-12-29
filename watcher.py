#!/usr/bin/env python3
"""Surveille des offres d'alternance et prévient sur le téléphone dès qu'une nouvelle apparaît.

Sources : les sites carrières Workday des entreprises de config.json (API publique, sans compte), et
La bonne alternance (API de l'État) si la variable LBA_TOKEN existe. Le watcher ne postule jamais.

    python3 watcher.py               un passage : cherche, filtre, prévient des nouvelles offres
    python3 watcher.py --dry-run     montre ce qui serait gardé, sans rien enregistrer ni envoyer
    python3 watcher.py --test-notify envoie une notification d'essai

Variables d'environnement (jamais dans le dépôt) :
    NTFY_TOPIC   le sujet ntfy, long et aléatoire : quiconque le connaît peut lire les alertes
    NTFY_SERVER  facultatif, https://ntfy.sh par défaut
    LBA_TOKEN    facultatif, le jeton de l'API La bonne alternance
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "config.json"
STATE = HERE / "state" / "seen.json"
LOG = HERE / "state" / "offres.csv"
USER_AGENT = "alternance-watcher/1.0 (veille personnelle d'offres d'alternance)"
# Secondes entre deux requêtes vers un même site, et nombre de sites interrogés en même temps.
PAUSE = float(os.environ.get("WATCHER_PAUSE", "1.0"))
WORKERS = int(os.environ.get("WATCHER_WORKERS", "8"))


@dataclass
class Offer:
    id: str
    title: str
    company: str
    place: str
    posted: str
    url: str
    source: str
    track: str = ""

    @property
    def origin(self) -> str:
        """La source technique : « workday:<tenant> » ou « lba »."""
        return ":".join(self.id.split(":")[:2]) if self.id.startswith("workday:") else self.id.split(":")[0]


# --- Texte -------------------------------------------------------------------------------------


def norm(text: str) -> str:
    """Minuscules, sans accents, espaces simples, avec un espace au début et à la fin."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = text.replace("’", "'").replace("–", "-").replace("—", "-")
    return " " + re.sub(r"\s+", " ", text).strip() + " "


def key(word: str) -> str:
    """Un mot de la config, comparable à `norm` ; une espace au bord veut dire « mot entier »."""
    core = norm(word).strip()
    return (" " if word.startswith(" ") else "") + core + (" " if word.endswith(" ") else "")


def has_any(text: str, words: list[str]) -> bool:
    return any(key(w) in text for w in words)


TRACKS = [
    ("IA / FDE", [" ia ", "ia/", "(ia)", " ai ", "ai/", "intelligence artificielle", "machine learning", "llm", "genai", "data", "forward deployed", "solutions engineer"]),
    ("DevSecOps", ["cyber", "securite", "security"]),
    ("DevOps", ["devops", "cloud", "sre", "site reliability", "infrastructure", "platform", "plateforme", "reseau", "systeme"]),
    ("Dev", []),
]


def track(title: str) -> str:
    text = norm(title)
    for name, words in TRACKS:
        if not words or has_any(text, words):
            return name
    return "Dev"


# --- Filtres -----------------------------------------------------------------------------------


def verdict(offer: Offer, config: dict) -> str | None:
    """None si l'offre est gardée, sinon la raison de l'écarter."""
    title = norm(offer.title)
    contracts = [w for w in config["contract_words"] if not any(key(w).strip() in key(n) for n in config["not_a_contract"])]
    # « Apprentissage automatique » est un métier (le machine learning), pas un contrat.
    if not has_any(title, contracts) and not (
        has_any(title, config["contract_words"]) and not has_any(title, config["not_a_contract"])
    ):
        return "pas une alternance"
    if has_any(title, config["excluded_words"]):
        return "stage, CDI ou autre"
    if not has_any(title, config["job_words"]):
        return "autre métier"
    place = norm(offer.place)
    if has_any(place, config["foreign_places"]):
        return "hors de France"
    if not has_any(place, config["french_places"]) and not re.search(r"\b\d{5}\b", place):
        # Lieu inconnu (« 2 Locations », vide) ou ville sans pays : seule une annonce en français est sans doute en
        # France. Un « apprentice » ou un « apprenticeship » sans pays est presque toujours au Royaume-Uni, aux
        # États-Unis ou en Suisse.
        if not has_any(title, config["french_contract_words"]):
            return "sans doute hors de France"
    return None


# --- HTTP --------------------------------------------------------------------------------------


def request(url: str, *, data: dict | None = None, headers: dict | None = None, tries: int = 4) -> dict:
    body = json.dumps(data).encode() if data is not None else None
    base = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if body is not None:
        base["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers={**base, **(headers or {})})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            # Trop de requêtes, ou le site est momentanément indisponible : on attend, puis on réessaie.
            if error.code in (429, 502, 503, 504) and attempt < tries - 1:
                wait = int(error.headers.get("Retry-After") or 0) or 5 * 3**attempt
                time.sleep(min(wait, 60))
                continue
            raise
        except urllib.error.URLError:
            if attempt < tries - 1:
                time.sleep(5 * 3**attempt)
                continue
            raise
    raise RuntimeError("unreachable")


# --- Sources -----------------------------------------------------------------------------------


def workday(site: dict, config: dict) -> list[Offer]:
    """Les offres d'un site carrières Workday, par son API publique de recherche (celle du site lui-même)."""
    base = f"https://{site['tenant']}.{site['host']}.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{site['tenant']}/{site['site']}/jobs"
    found: dict[str, Offer] = {}
    for term in config["search_terms"]:
        offset = 0
        while offset < config["max_results_per_search"]:
            page = request(api, data={"appliedFacets": site.get("facets", {}), "limit": 20, "offset": offset, "searchText": term})
            postings = page.get("jobPostings") or []
            for job in postings:
                path = job.get("externalPath")
                if not path or path in found:
                    continue
                found[path] = Offer(
                    id=f"workday:{site['tenant']}:{path}",
                    title=job.get("title", ""),
                    company=site["company"],
                    place=job.get("locationsText") or place_from_path(path),
                    posted=job.get("postedOn") or "",
                    url=f"{base}/{site['site']}{path}",
                    source=f"Workday {site['company']}",
                )
            offset += 20
            if len(postings) < 20 or offset >= (page.get("total") or 0):
                break
            time.sleep(PAUSE)
        time.sleep(PAUSE)
    return list(found.values())


def place_from_path(path: str) -> str:
    """Workday met le lieu dans l'adresse de l'offre (/job/<lieu>/<titre>) quand il ne le donne pas à part."""
    parts = path.strip("/").split("/")
    return parts[1].replace("-", " ") if len(parts) >= 3 and parts[0] == "job" else ""


def la_bonne_alternance(config: dict, token: str) -> list[Offer]:
    """Les offres de La bonne alternance, pour les métiers de config.json (codes ROME), dans toute la France."""
    lba = config["lba"]
    params = [("romes", ",".join(lba["romes"])), ("target_diploma_level", lba["target_diploma_level"])]
    params += [("departements", d) for d in lba["departements"]]  # vide : toute la France
    page = request(f"{lba['url']}?{urllib.parse.urlencode(params)}", headers={"Authorization": f"Bearer {token}"})
    offers = []
    for job in page.get("jobs") or []:
        ident = job.get("identifier") or {}
        offer = job.get("offer") or {}
        place = job.get("workplace") or {}
        location = place.get("location") or {}
        offers.append(
            Offer(
                id=f"lba:{ident.get('id') or ident.get('partner_job_id')}",
                title=offer.get("title") or "",
                company=place.get("brand") or place.get("name") or place.get("legal_name") or "",
                place=location.get("address") or "",
                posted=((offer.get("publication") or {}).get("creation") or "")[:10],
                url=(job.get("apply") or {}).get("url") or "",
                source=f"La bonne alternance ({ident.get('partner_label') or 'LBA'})",
            )
        )
    return offers


# --- État, journal, notifications --------------------------------------------------------------


def load_state() -> tuple[dict[str, str], set[str]] | None:
    """Les offres déjà vues, et les sources qui ont déjà réussi un passage complet."""
    if not STATE.exists():
        return None
    data = json.loads(STATE.read_text(encoding="utf-8"))
    if "seen" not in data:  # ancien format : rien que les offres vues
        data = {"seen": data, "ready": sorted({Offer(i, "", "", "", "", "", "").origin for i in data})}
    return data["seen"], set(data["ready"])


def save_state(seen: dict[str, str], ready: set[str]) -> None:
    STATE.parent.mkdir(exist_ok=True)
    data = {"ready": sorted(ready), "seen": seen}
    STATE.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def log(offers: list[Offer]) -> None:
    """Ajoute les nouvelles offres à state/offres.csv, dans l'ordre des colonnes du Google Sheet de suivi."""
    new_file = not LOG.exists()
    with LOG.open("a", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        if new_file:
            out.writerow(["Date trouvée", "Intitulé du poste", "Entreprise", "Ville", "Piste", "Site source", "Lien"])
        today = datetime.now().strftime("%d/%m/%Y")
        for o in offers:
            out.writerow([today, o.title, o.company, o.place, o.track, o.source, o.url])


def notify(title: str, message: str, click: str | None = None, tags: list[str] | None = None) -> None:
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        print("  (pas de NTFY_TOPIC : notification non envoyée)", file=sys.stderr)
        return
    server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    payload = {"topic": topic, "title": title, "message": message, "tags": tags or [], "priority": 4}
    if click:
        payload["click"] = click
        payload["actions"] = [{"action": "view", "label": "Voir l'offre", "url": click}]
    request(server, data=payload)


# --- Passage -----------------------------------------------------------------------------------


def run(dry_run: bool) -> int:
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    started = time.monotonic()
    offers: list[Offer] = []
    problems: list[str] = []
    succeeded: set[str] = set()

    # Les entreprises en parallèle ; chez chacune, une requête à la fois.
    sites = [s for s in config["workday"] if s["tenant"] not in config["excluded_tenants"]]
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(workday, site, config): site for site in sites}
        for future in as_completed(futures):
            try:
                offers += future.result()
                succeeded.add(f"workday:{futures[future]['tenant']}")
            except Exception as error:  # une source en panne ne doit pas bloquer les autres
                problems.append(f"Workday {futures[future]['company']} : {error}")
    token = os.environ.get("LBA_TOKEN")
    if token:
        try:
            offers += la_bonne_alternance(config, token)
            succeeded.add("lba")
        except Exception as error:
            problems.append(f"La bonne alternance : {error}")

    kept: list[Offer] = []
    for offer in offers:
        if verdict(offer, config) is None:
            offer.track = track(offer.title)
            kept.append(offer)

    state = load_state()
    seen, ready = state or ({}, set())
    new = [o for o in kept if o.id not in seen]
    # Une source qui n'a encore jamais réussi un passage (premier lancement, ou refus du site jusqu'ici)
    # enregistre d'abord ce qu'elle a déjà en ligne, sans alerte : sinon tout semblerait nouveau.
    to_notify = [o for o in new if o.origin in ready]
    elapsed = time.monotonic() - started

    print(f"{len(offers)} offres lues, {len(kept)} gardées, {len(new)} nouvelles ({elapsed:.0f} s)")
    for o in new:
        print(f"  + [{o.track}] {o.title} | {o.company} | {o.place} | {o.posted}\n    {o.url}")
    for source in sorted({o.source for o in offers}):
        read = [o for o in offers if o.source == source]
        work_study = sum(verdict(o, config) != "pas une alternance" for o in read)
        good = sum(o.source == source for o in kept)
        print(f"  {source}: {len(read)} lues, {work_study} alternances, {good} gardées")
    for p in problems:
        print(f"  ! {p}", file=sys.stderr)

    if dry_run:
        return 0

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for o in kept:
        seen.setdefault(o.id, now)
    save_state(seen, ready | succeeded)
    if new:
        log(new)

    for origin in sorted(succeeded - ready):
        print(f"Premier passage réussi pour {origin} : ses offres sont enregistrées, sans notification.")

    limit = config["max_notifications_per_run"]
    for o in to_notify[:limit]:
        notify(
            f"{o.company} : {o.title}"[:250],
            f"{o.track} · {o.place or 'lieu non précisé'} · {o.posted}\n{o.source}",
            click=o.url,
            tags=["briefcase"],
        )
    if len(to_notify) > limit:
        notify("Alternance : d'autres offres", f"{len(to_notify) - limit} autres nouvelles offres, voir state/offres.csv.")
    if problems and not new:
        print("Des sources ont échoué ; elles seront réessayées au prochain passage.", file=sys.stderr)
    return 0


def load_env() -> None:
    """Lit .env (à côté du script, jamais commité) sans écraser les variables déjà définies."""
    path = HERE / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and not name.startswith("#"):
            os.environ.setdefault(name.strip(), value.strip().strip('"'))


def main() -> int:
    load_env()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="montre les offres gardées sans rien enregistrer")
    parser.add_argument("--test-notify", action="store_true", help="envoie une notification d'essai")
    args = parser.parse_args()
    if args.test_notify:
        notify(
            "Test : alternance-watcher",
            "Si tu lis ceci, les alertes arriveront bien sur ce téléphone.",
            click="https://github.com/",
            tags=["white_check_mark"],
        )
        print("Notification d'essai envoyée." if os.environ.get("NTFY_TOPIC") else "NTFY_TOPIC manquant.")
        return 0
    return run(args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
