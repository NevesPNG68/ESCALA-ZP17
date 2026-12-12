from __future__ import annotations

import base64
import hashlib
import json
import re
import ssl
import tempfile
import unicodedata
import urllib.parse
import urllib.request
from urllib.error import HTTPError, URLError
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from processar_escalas_2026 import extract_publication

BASE = Path(__file__).resolve().parents[1]
TARGET_YEAR = 2026
SOURCES = (
    "https://www.marinha.mil.br/cppr/praticagem",
    "https://www.marinha.mil.br/cppr/praticagem_arquivo",
)
MONTHS = {name: index for index, name in enumerate(
    ("janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"), 1
)}
HEADERS = {
    "ESCALAS": ["ID", "ANO", "MES", "COMPETENCIA", "VERSAO", "DATA", "DIA_SEMANA", "ORDEM", "TRIGRAMA", "NOME_PRATICO", "SITUACAO", "DIA_TRABALHADO", "OBSERVACAO", "ARQUIVO_ORIGEM", "CAMINHO_ARQUIVO", "PAGINA_ORIGEM", "DATA_IMPORTACAO"],
    "PUBLICACOES": ["ID_PUBLICACAO", "ANO", "MES", "COMPETENCIA", "VERSAO", "DATA_PUBLICACAO", "NOME_ARQUIVO", "CAMINHO_LOCAL", "URL_ORIGEM", "HASH_SHA256", "TAMANHO_BYTES", "DATA_DOWNLOAD", "STATUS", "OBSERVACAO"],
    "ALTERACOES": ["ID_ALTERACAO", "COMPETENCIA", "VERSAO_ANTERIOR", "VERSAO_NOVA", "DATA", "ORDEM", "TRIGRAMA", "NOME_PRATICO", "TIPO_ALTERACAO", "VALOR_ANTERIOR", "VALOR_NOVO", "ARQUIVO_ANTERIOR", "ARQUIVO_NOVO", "DATA_COMPARACAO"],
    "PENDENCIAS": ["ID_PENDENCIA", "COMPETENCIA", "VERSAO", "ARQUIVO", "PAGINA", "TRECHO_ORIGINAL", "CAMPO_AFETADO", "MOTIVO", "SUGESTAO_DE_REVISAO", "STATUS_REVISAO"],
}
KNOWN_URLS = (
    # Escala oficial de dezembro publicada pela CPPR.
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_12-2026_0.pdf",
    # Publicado pela CPPR em 02/11/2026; link oficial de novembro.
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_11-2026.pdf",
    # Links conferidos na pagina oficial em 29/10/2026.
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_10-2026%20-%20ALT_02.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_10-2026%20-%20ALT_01.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_9-2026%20ALT_1.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_8-2026-%20ALT_1.pdf",

    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/2026-03/EscalaDeRodizio_ZP17_1-2026.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_3-2026.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_3-2026%20ALT%202.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_4-2026.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_4-2026%20ALT_01.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_5-2026.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_5-2026%20-%20ALT_1.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_5-2026%20-%20ALT_2.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_6-2026.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_6-2026%20-%20ALT_1.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_7-2026.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_7-2026%20-%20ALT_1.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_9-2026.pdf",
    "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/EscalaDeRodizio_ZP17_10-2026.pdf",
)


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.href, self.text = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.text = []

    def handle_data(self, data):
        if self.href:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            self.links.append((self.href, " ".join(self.text)))
            self.href, self.text = None, []


def fetch(url: str) -> bytes:
    host = urllib.parse.urlparse(url).hostname
    if host not in {"www.marinha.mil.br", "assets.marinha.mil.br"}:
        raise ValueError(f"Dominio oficial nao permitido: {host}")
    request = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36",
        "Accept": "text/html,application/pdf,application/xhtml+xml,*/*;q=0.8",
        "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.7",
    })
    # ExceÃ§Ã£o aprovada pelo responsÃ¡vel pelo projeto: o host fica restrito aos
    # dois domÃ­nios oficiais conferidos acima. A resposta ainda precisa ser PDF
    # e passar pela extraÃ§Ã£o da competÃªncia antes de integrar a base.
    context = ssl._create_unverified_context()
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30, context=context) as response:
                return response.read()
        except HTTPError as exc:
            if exc.code not in {429, 500, 502, 503, 504} or attempt == 2:
                raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise


def clean(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", value.lower())
                   if not unicodedata.combining(c))


def identify(label: str, url: str):
    text = clean(urllib.parse.unquote(f"{label} {url}"))
    if "escala" not in text or "rodizio" not in text or not re.search(r"zp\s*-?\s*17", text):
        return None
    year_match = re.search(r"(?<!\d)(20\d{2})(?!\d)", text)
    if not year_match or int(year_match.group(1)) != TARGET_YEAR:
        return None
    year = int(year_match.group(1))
    month = next((number for name, number in MONTHS.items() if name in text), None)
    if month is None:
        numeric = re.search(r"zp\s*-?\s*17[_\s-]+(1[0-2]|[1-9])[-_/ ]+20\d{2}", text)
        month = int(numeric.group(1)) if numeric else None
    if month is None:
        return None
    alt = re.search(r"alt(?:eracao)?[_\s-]*0*(\d+)", text)
    version = f"ALT-{int(alt.group(1)):02d}" if alt else "ORIGINAL"
    return year, month, version


def existing_candidates():
    path = BASE / "PLANILHA" / "Escala_ZP17_2026.xlsx"
    if not path.exists():
        return []
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
        sheet = workbook["PUBLICACOES"]
        rows = list(sheet.iter_rows(values_only=True))
        headers = [str(value or "").strip() for value in rows[0]] if rows else []
        index = {header: position for position, header in enumerate(headers)}
        candidates = []
        for row in rows[1:]:
            status = row[index["STATUS"]] if "STATUS" in index else ""
            url = row[index["URL_ORIGEM"]] if "URL_ORIGEM" in index else ""
            if status == "NAO_LOCALIZADO" or not url:
                continue
            year = int(row[index["ANO"]]) if "ANO" in index and row[index["ANO"]] else TARGET_YEAR
            month = int(row[index["MES"]]) if "MES" in index and row[index["MES"]] else 0
            if year != TARGET_YEAR or not 1 <= month <= 12:
                continue
            candidates.append({
                "year": year,
                "month": month,
                "version": str(row[index["VERSAO"]] or "ORIGINAL"),
                "url": str(url),
                "label": str(row[index["NOME_ARQUIVO"]] or "Documento preservado"),
            })
        workbook.close()
        return candidates
    except (KeyError, TypeError, ValueError):
        return []


def add_candidate(found, candidate):
    candidate = dict(candidate)
    candidate["url"] = candidate["url"].replace("https://www.marinha.mil.br/", "https://assets.marinha.mil.br/")
    found[(candidate["year"], candidate["month"], candidate["version"], candidate["url"])] = candidate


class SourceUnavailable(RuntimeError):
    def __init__(self, candidates):
        super().__init__("Pagina atual da CPPR indisponivel; novas publicacoes nao puderam ser verificadas")
        self.candidates = candidates


def discover():
    found = {}
    for candidate in existing_candidates():
        add_candidate(found, candidate)
    confirmed_pages = set()
    for page in SOURCES:
        parser = Links()
        try:
            parser.feed(fetch(page).decode("utf-8", errors="replace"))
        except (HTTPError, URLError, TimeoutError) as exc:
            print(f"DIAGNOSTICO pagina {page}: {type(exc).__name__}: {exc}", flush=True)
            # O servidor de arquivos também disponibiliza as páginas oficiais.
            try:
                parser.feed(fetch(page.replace("www.marinha", "assets.marinha")).decode("utf-8", errors="replace"))
            except (HTTPError, URLError, TimeoutError):
                continue
        for href, label in parser.links:
            url = urllib.parse.urljoin(page, href)
            item = identify(label, url)
            if item:
                confirmed_pages.add(page)
                add_candidate(found, {"year": item[0], "month": item[1], "version": item[2], "url": url, "label": " ".join(label.split())})
    for url in KNOWN_URLS:
        item = identify("Escala de Rodizio Unica ZP-17", url)
        if item:
            add_candidate(found, {"year": item[0], "month": item[1], "version": item[2], "url": url, "label": "Documento oficial confirmado"})
    if SOURCES[0] not in confirmed_pages:
        probe_official_names(found)
        raise SourceUnavailable(sorted(found.values(), key=lambda item: (item["year"], item["month"], version_rank(item["version"]), item["url"])))
    return sorted(found.values(), key=lambda item: (item["year"], item["month"], version_rank(item["version"]), item["url"]))


def probe_official_names(found):
    now = datetime.now()
    periods = {(TARGET_YEAR, now.month), (TARGET_YEAR, now.month % 12 + 1)}
    known_months = [key[1] for key in found if key[0] == TARGET_YEAR]
    if known_months:
        periods.add((TARGET_YEAR, max(known_months)))
    base = "https://assets.marinha.mil.br/cppr/sites/www.marinha.mil.br.cppr/files/"
    for year, month in periods:
        if year != TARGET_YEAR:
            continue
        names = [f"EscalaDeRodizio_ZP17_{month}-{year}.pdf", f"EscalaDeRodizio_ZP17_{month}-{year}_0.pdf", f"EscalaDeRodizio_ZP17_{month}-{year}_1.pdf"]
        for alt in range(1, 11):
            names.extend((
                f"EscalaDeRodizio_ZP17_{month}-{year} - ALT_{alt}.pdf",
                f"EscalaDeRodizio_ZP17_{month}-{year} - ALT_{alt:02d}.pdf",
                f"EscalaDeRodizio_ZP17_{month}-{year} ALT_{alt}.pdf",
                f"EscalaDeRodizio_ZP17_{month}-{year}- ALT_{alt}.pdf",
                f"EscalaDeRodizio_ZP17_{month}-{year} ALT_{alt:02d}.pdf",
                f"EscalaDeRodizio_ZP17_{month}-{year} ALT {alt}.pdf",
            ))
        for name in names:
            url = base + urllib.parse.quote(name)
            key_item = identify("Escala de Rodizio Unica ZP-17", url)
            if not key_item or any(key[:3] == key_item for key in found):
                continue
            try:
                data = fetch(url)
            except (HTTPError, URLError, TimeoutError):
                continue
            if data.startswith(b"%PDF"):
                add_candidate(found, {"year": key_item[0], "month": key_item[1], "version": key_item[2], "url": url, "label": "PDF oficial localizado por verificacao mensal"})


def version_rank(value):
    return 0 if value == "ORIGINAL" else int(re.search(r"\d+", value).group())


def rows_and_changes(publications, checked_at):
    scale_rows, publication_rows, pending_rows, changes = [], [], [], []
    eid = pid = qid = aid = 1
    by_competence = {}
    for publication in publications:
        competence = publication["competencia"]
        year, month = map(int, competence.split("-"))
        by_competence.setdefault(competence, []).append(publication)
        for record in publication["registros"]:
            worked_day = "SIM" if record["situacao"] == "PRATICO_EM_SERVICO" else "NÃO"
            scale_rows.append([f"ESC-{eid:06d}", year, month, competence, publication["versao"], record["data"], record["dia_semana"], record["ordem"], record["trigrama"], record["nome"], record["situacao"], worked_day, record["observacao"], publication["arquivo"], record["caminho_arquivo"], record["pagina_original"], checked_at]); eid += 1
        meta = publication["meta"]
        publication_rows.append([f"PUB-{pid:04d}", year, month, competence, publication["versao"], publication["data_publicacao"], publication["arquivo"], "", publication["url_origem"], meta["hash"], meta["size"], checked_at, "PROCESSADO_COM_PENDENCIAS" if publication["pendencias"] else "PROCESSADO", f"{len(publication['pendencias'])} pendencia(s)" if publication["pendencias"] else ""]); pid += 1
        for issue in publication["pendencias"]:
            pending_rows.append([f"PEN-{qid:05d}", competence, publication["versao"], publication["arquivo"], issue["pagina"], issue["trecho_original"], issue["campo_afetado"], issue["motivo"], issue["sugestao_de_revisao"], "PENDENTE"]); qid += 1
    years = sorted({int(item["competencia"][:4]) for item in publications})
    for year in years:
        for month in range(1, 13):
            competence = f"{year}-{month:02d}"
            if competence not in by_competence:
                publication_rows.append([f"PUB-{pid:04d}", year, month, competence, "", "", "", "", "", "", 0, checked_at, "NAO_LOCALIZADO", "NAO LOCALIZADO NA FONTE OFICIAL"]); pid += 1
    for competence, versions in by_competence.items():
        versions.sort(key=lambda item: version_rank(item["versao"]))
        for previous, current in zip(versions, versions[1:]):
            key = lambda row: (row["situacao"], row["data"], row["ordem"])
            old, new = {key(row): row for row in previous["registros"]}, {key(row): row for row in current["registros"]}
            for position in sorted(set(old) | set(new)):
                before, after = old.get(position), new.get(position)
                if before and after and before["trigrama"] == after["trigrama"]:
                    continue
                row = after or before
                kind = "INCLUSAO" if not before else "EXCLUSAO" if not after else "MUDANCA_TRIGRAMA"
                changes.append([f"ALT-{aid:05d}", competence, previous["versao"], current["versao"], row["data"], row["ordem"], row["trigrama"], row["nome"], kind, before["trigrama"] if before else "", after["trigrama"] if after else "", previous["arquivo"], current["arquivo"], checked_at]); aid += 1
    return {"ESCALAS": scale_rows, "PUBLICACOES": publication_rows, "ALTERACOES": changes, "PENDENCIAS": pending_rows}


def write_workbook(tables, path):
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, headers in HEADERS.items():
        sheet = workbook.create_sheet(name)
        sheet.append(headers)
        for row in tables[name]:
            sheet.append(row)
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.fill = PatternFill("solid", fgColor="123C4A")
            cell.font = Font(color="FFFFFF", bold=True)
        for column in sheet.columns:
            letter = column[0].column_letter
            sheet.column_dimensions[letter].width = min(42, max(10, max(len(str(cell.value or "")) for cell in column) + 2))
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)


def write_parts(path):
    target = path.with_suffix(path.suffix + ".parts2")
    target.mkdir(parents=True, exist_ok=True)
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    chunks = [encoded[index:index + 20000] for index in range(0, len(encoded), 20000)]
    for old in target.glob("part-*.txt"):
        old.unlink()
    (target / "manifest.txt").write_text(f"{len(chunks)} 20000\n", encoding="ascii")
    for index, chunk in enumerate(chunks):
        (target / f"part-{index:03d}.txt").write_text(chunk, encoding="ascii")


def dedupe_publications(publications):
    """A CPPR pode servir o mesmo documento em mais de uma URL (ex.: _0.pdf).
    Mesmo conteudo (hash) -> mantem uma; versao igual com conteudo diferente -> mantem a de
    publicacao mais recente e avisa."""
    chosen = {}
    for item in publications:
        key = (item["competencia"], item["versao"])
        current = chosen.get(key)
        if current is None:
            chosen[key] = item
            continue
        if current["meta"]["hash"] == item["meta"]["hash"]:
            print(f"AVISO: {item['arquivo']} e copia identica de {current['arquivo']}; ignorada", flush=True)
            continue
        print(f"AVISO: {key} com conteudos diferentes ({current['arquivo']} x {item['arquivo']}); mantida a publicacao mais recente", flush=True)
        if (item["data_publicacao"] or "") >= (current["data_publicacao"] or ""):
            chosen[key] = item
    order = {id(item): index for index, item in enumerate(publications)}
    return sorted(chosen.values(), key=lambda item: order[id(item)])


def main():
    checked_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    source_confirmed = True
    try:
        candidates = discover()
    except SourceUnavailable as exc:
        candidates = exc.candidates
        source_confirmed = False
        print(f"AVISO: {exc}. Processando apenas links oficiais ja conhecidos.", flush=True)
    if not candidates:
        raise RuntimeError("Nenhuma publicacao oficial ZP-17 de 2026 em diante foi localizada")
    publications = []
    with tempfile.TemporaryDirectory(prefix="zp17-") as folder:
        folder = Path(folder)
        for candidate in candidates:
            print(f"Lendo {candidate['month']:02d} {candidate['version']}: {candidate['url']}", flush=True)
            data = fetch(candidate["url"])
            if not data.startswith(b"%PDF"):
                raise RuntimeError(f"Arquivo oficial nao e PDF: {candidate['url']}")
            filename = urllib.parse.unquote(Path(urllib.parse.urlparse(candidate["url"]).path).name)
            path = folder / filename
            path.write_bytes(data)
            publication = extract_publication(path, candidate["month"], candidate["version"], candidate["url"], checked_at, candidate["year"])
            if not publication["registros"] or publication["pendencias"]:
                print("DIAGNOSTICO", filename, "paginas=", publication["paginas"], "registros=", len(publication["registros"]), json.dumps(publication["pendencias"], ensure_ascii=False)[:3000], flush=True)
                raise RuntimeError(f"Extracao incompleta: {filename}; base anterior preservada")
            publication["meta"] = {"hash": hashlib.sha256(data).hexdigest(), "size": len(data)}
            publications.append(publication)
    publications = dedupe_publications(publications)
    if not any(item["registros"] for item in publications):
        raise RuntimeError("Os PDFs foram encontrados, mas nenhum registro seguro foi extraido")
    tables = rows_and_changes(publications, checked_at)
    workbook_path = BASE / "PLANILHA" / "Escala_ZP17_2026.xlsx"
    write_workbook(tables, workbook_path)
    write_parts(workbook_path)
    status = {"checked_at": checked_at, "status": "ATUALIZADO" if source_confirmed else "CONSULTA_PARCIAL", "source": SOURCES[0], "publications": len(publications), "records": len(tables["ESCALAS"]), "years": sorted({item["competencia"][:4] for item in publications})}
    output = BASE / "APP" / "data" / "update-status.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(status, ensure_ascii=False))


if __name__ == "__main__":
    main()
