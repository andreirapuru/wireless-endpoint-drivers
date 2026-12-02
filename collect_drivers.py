#!/usr/bin/env python3
"""Inventário de drivers wireless em Cisco Catalyst 9800 via SSH.

O script apenas executa comandos ``show`` e não altera a controladora.
"""

from __future__ import annotations

import argparse
import csv
import getpass
import logging
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from netmiko import ConnectHandler
from netmiko.exceptions import NetmikoAuthenticationException, NetmikoTimeoutException


UNKNOWN = "Unknown"
MAC_PATTERN = re.compile(
    r"(?<![0-9A-Fa-f])(?:"
    r"(?:[0-9A-Fa-f]{4}\.){2}[0-9A-Fa-f]{4}|"
    r"(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}"
    r")(?![0-9A-Fa-f])"
)
FIELD_PATTERNS = {
    "device_type": r"^\s*Device Type\s*:\s*(.*?)\s*$",
    "device_name": r"^\s*Device Name\s*:\s*(.*?)\s*$",
    "software_version": r"^\s*Software Version\s*:\s*(.*?)\s*$",
    "device_os": r"^\s*Device OS\s*:\s*(.*?)\s*$",
    "device_vendor": r"^\s*Device Vendor\s*:\s*(.*?)\s*$",
    "hardware_model": r"^\s*Hardware Model\s*:\s*(.*?)\s*$",
}
INVENTORY_FIELDS = [
    "mac_address",
    "wlc_hosts",
    "collection_timestamp_utc",
    "device_vendor",
    "hardware_model",
    "software_version",
    "device_os",
    "device_type",
    "device_name",
    "data_status",
    "collection_error",
]
SUMMARY_FIELDS = [
    "device_vendor",
    "hardware_model",
    "software_version",
    "device_os",
    "data_status",
    "endpoint_count",
    "percentage",
]
HISTORY_FIELDS = ["first_seen_utc", "last_seen_utc", *INVENTORY_FIELDS]


@dataclass(frozen=True)
class WlcConfig:
    host: str
    port: int
    device_type: str
    username: str | None
    password: str | None
    secret: str | None
    use_keys: bool
    conn_timeout: int
    read_timeout: int


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def file_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def clean(value: str | None) -> str:
    value = (value or "").strip()
    return value if value else UNKNOWN


def normalise_mac(value: str) -> str:
    """Converte aabb.ccdd.eeff, aa:bb:cc:dd:ee:ff ou aa-bb-cc-dd-ee-ff em aabb.ccdd.eeff."""
    compact = re.sub(r"[^0-9A-Fa-f]", "", value).lower()
    if len(compact) != 12 or not re.fullmatch(r"[0-9a-f]{12}", compact):
        raise ValueError(f"MAC inválido: {value}")
    return f"{compact[0:4]}.{compact[4:8]}.{compact[8:12]}"


def extract_macs(summary_output: str) -> list[str]:
    """Extrai e deduplica MACs do retorno de ``show wireless client summary``."""
    return sorted({normalise_mac(match.group(0)) for match in MAC_PATTERN.finditer(summary_output)})


def parse_classifier_detail(mac: str, output: str, wlc_host: str, timestamp: str) -> dict[str, str]:
    record = {
        "mac_address": mac,
        "wlc_hosts": wlc_host,
        "collection_timestamp_utc": timestamp,
        "collection_error": "",
    }
    for key, pattern in FIELD_PATTERNS.items():
        match = re.search(pattern, output, re.IGNORECASE | re.MULTILINE)
        record[key] = clean(match.group(1) if match else None)

    has_analytics = any(record[key] != UNKNOWN for key in ("hardware_model", "software_version", "device_vendor", "device_os"))
    record["data_status"] = "Collected" if has_analytics else "Unknown / not reported by Device Classifier"
    return record


def error_record(mac: str, wlc_host: str, timestamp: str, error: str) -> dict[str, str]:
    record = {field: UNKNOWN for field in INVENTORY_FIELDS}
    record.update(
        {
            "mac_address": mac,
            "wlc_hosts": wlc_host,
            "collection_timestamp_utc": timestamp,
            "data_status": "Collection error",
            "collection_error": error,
        }
    )
    return record


def prompt_wlcs() -> list[WlcConfig]:
    """Solicita endereços e credenciais comuns, sem gravar as senhas."""
    hosts = []
    while not hosts:
        hosts = list(dict.fromkeys(part.strip() for part in input(
            "IP ou nome das WLCs (separe várias por vírgula): "
        ).split(",") if part.strip()))
        if not hosts:
            print("Informe ao menos uma WLC.")
    username = ""
    while not username:
        username = input("Usuário SSH: ").strip()
    password = ""
    while not password:
        password = getpass.getpass("Senha SSH: ")
    secret = getpass.getpass("Senha enable (Enter se não necessária): ") or None
    return [WlcConfig(host, 22, "cisco_xe", username, password, secret, False, 20, 30) for host in hosts]


def collect_from_wlc(wlc: WlcConfig, max_clients: int | None) -> tuple[str, list[dict[str, str]], str | None]:
    """Coleta uma controladora, sempre fechando a sessão SSH."""
    timestamp = utc_now()
    connection: Any = None
    try:
        if not wlc.username:
            raise RuntimeError("usuário ausente")
        if not wlc.password and not wlc.use_keys:
            raise RuntimeError("senha ausente")
        connection = ConnectHandler(
            device_type=wlc.device_type,
            host=wlc.host,
            port=wlc.port,
            username=wlc.username,
            password=wlc.password,
            secret=wlc.secret,
            use_keys=wlc.use_keys,
            conn_timeout=wlc.conn_timeout,
            banner_timeout=wlc.conn_timeout,
            auth_timeout=wlc.conn_timeout,
            fast_cli=False,
        )
        if wlc.secret:
            connection.enable()
        connection.send_command("terminal length 0", read_timeout=wlc.read_timeout)
        summary = connection.send_command("show wireless client summary", read_timeout=wlc.read_timeout)
        macs = extract_macs(summary)
        if max_clients is not None:
            macs = macs[:max_clients]
        logging.info("%s: %d cliente(s) encontrado(s).", wlc.host, len(macs))

        records: list[dict[str, str]] = []
        for position, mac in enumerate(macs, start=1):
            try:
                output = connection.send_command(
                    f"show device classifier mac-address {mac} detail", read_timeout=wlc.read_timeout
                )
                records.append(parse_classifier_detail(mac, output, wlc.host, timestamp))
            except Exception as exc:  # Continua a coleta dos demais endpoints.
                logging.warning("%s: falha no MAC %s: %s", wlc.host, mac, exc)
                records.append(error_record(mac, wlc.host, timestamp, str(exc)))
            if position % 100 == 0:
                logging.info("%s: %d/%d clientes processados.", wlc.host, position, len(macs))
        return wlc.host, records, None
    except (NetmikoTimeoutException, NetmikoAuthenticationException, OSError, RuntimeError) as exc:
        return wlc.host, [], str(exc)
    except Exception as exc:  # Mantém uma WLC indisponível sem interromper as outras.
        logging.exception("Falha inesperada em %s", wlc.host)
        return wlc.host, [], str(exc)
    finally:
        if connection is not None:
            connection.disconnect()


def score(record: dict[str, str]) -> int:
    return sum(record.get(field, UNKNOWN) != UNKNOWN for field in ("device_vendor", "hardware_model", "software_version", "device_os"))


def deduplicate(records: Iterable[dict[str, str]]) -> list[dict[str, str]]:
    """Mantém o registro mais completo por MAC e agrega as WLCs que o viram."""
    grouped: dict[str, list[dict[str, str]]] = {}
    for record in records:
        grouped.setdefault(record["mac_address"], []).append(record)
    result: list[dict[str, str]] = []
    for mac, candidates in grouped.items():
        best = dict(max(candidates, key=score))
        best["wlc_hosts"] = ";".join(sorted({candidate["wlc_hosts"] for candidate in candidates}))
        errors = sorted({candidate["collection_error"] for candidate in candidates if candidate["collection_error"]})
        best["collection_error"] = " | ".join(errors)
        best["mac_address"] = mac
        result.append(best)
    return sorted(result, key=lambda item: item["mac_address"])


def write_csv(path: Path, fields: list[str], rows: Iterable[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def build_summary(records: list[dict[str, str]]) -> list[dict[str, str]]:
    counter = Counter(
        (record["device_vendor"], record["hardware_model"], record["software_version"], record["device_os"], record["data_status"])
        for record in records
    )
    total = len(records)
    return [
        {
            "device_vendor": vendor,
            "hardware_model": model,
            "software_version": version,
            "device_os": os_name,
            "data_status": status,
            "endpoint_count": amount,
            "percentage": f"{(amount / total * 100) if total else 0:.2f}",
        }
        for (vendor, model, version, os_name, status), amount in sorted(counter.items(), key=lambda item: (-item[1], item[0]))
    ]


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def merge_history(current: list[dict[str, str]], history_path: Path) -> list[dict[str, str]]:
    prior = {row["mac_address"]: row for row in read_csv(history_path) if row.get("mac_address")}
    merged: dict[str, dict[str, str]] = dict(prior)
    for record in current:
        old = prior.get(record["mac_address"])
        if not old:
            merged[record["mac_address"]] = {"first_seen_utc": record["collection_timestamp_utc"], "last_seen_utc": record["collection_timestamp_utc"], **record}
            continue
        combined = {**old, **record}
        combined["first_seen_utc"] = old.get("first_seen_utc") or record["collection_timestamp_utc"]
        combined["last_seen_utc"] = record["collection_timestamp_utc"]
        # Um campo ausente na execução atual não apaga um dado já obtido anteriormente.
        for field in ("device_vendor", "hardware_model", "software_version", "device_os", "device_type", "device_name"):
            if record.get(field) == UNKNOWN and old.get(field) and old[field] != UNKNOWN:
                combined[field] = old[field]
        merged[record["mac_address"]] = combined
    return sorted(merged.values(), key=lambda item: item["mac_address"])


def configure_logging(log_path: Path, level: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=getattr(logging, level.upper()),
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(log_path, encoding="utf-8"), logging.StreamHandler()],
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Coleta inventário de drivers wireless nas WLCs Catalyst 9800.")
    parser.add_argument("--output-dir", type=Path, default=Path("reports"), help="Diretório dos relatórios.")
    parser.add_argument("--history-file", type=Path, default=Path("history/wireless_clients_history.csv"), help="CSV consolidado entre execuções.")
    parser.add_argument("--no-history", action="store_true", help="Não atualiza o histórico consolidado.")
    parser.add_argument("--wlc-workers", type=int, default=1, help="Número máximo de WLCs consultadas em paralelo (padrão: 1).")
    parser.add_argument("--max-clients", type=int, help="Limita clientes por WLC; útil para testes.")
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.wlc_workers < 1 or (args.max_clients is not None and args.max_clients < 1):
        print("--wlc-workers e --max-clients devem ser maiores que zero.", file=sys.stderr)
        return 2
    stamp = file_stamp()
    configure_logging(args.output_dir.parent / "logs" / f"collect_{stamp}.log", args.log_level)
    try:
        wlcs = prompt_wlcs()
    except (EOFError, KeyboardInterrupt):
        logging.error("Entrada cancelada; nenhuma coleta foi iniciada.")
        return 2

    records: list[dict[str, str]] = []
    failures: list[dict[str, str]] = []
    with ThreadPoolExecutor(max_workers=min(args.wlc_workers, len(wlcs))) as pool:
        futures = [pool.submit(collect_from_wlc, wlc, args.max_clients) for wlc in wlcs]
        for future in as_completed(futures):
            host, wlc_records, failure = future.result()
            records.extend(wlc_records)
            if failure:
                failures.append({"wlc_host": host, "collection_timestamp_utc": utc_now(), "error": failure})
                logging.error("%s: coleta indisponível: %s", host, failure)

    inventory = deduplicate(records)
    summary = build_summary(inventory)
    inventory_latest = args.output_dir / "wireless_clients_inventory.csv"
    summary_latest = args.output_dir / "wireless_drivers_summary.csv"
    write_csv(inventory_latest, INVENTORY_FIELDS, inventory)
    write_csv(summary_latest, SUMMARY_FIELDS, summary)
    write_csv(args.output_dir / f"wireless_clients_inventory_{stamp}.csv", INVENTORY_FIELDS, inventory)
    write_csv(args.output_dir / f"wireless_drivers_summary_{stamp}.csv", SUMMARY_FIELDS, summary)
    if failures:
        write_csv(args.output_dir / f"wlc_failures_{stamp}.csv", ["wlc_host", "collection_timestamp_utc", "error"], failures)
    if not args.no_history:
        write_csv(args.history_file, HISTORY_FIELDS, merge_history(inventory, args.history_file))

    logging.info("Concluído: %d MAC(s) únicos; %d WLC(s) com falha.", len(inventory), len(failures))
    print(f"Inventário atual: {inventory_latest}")
    print(f"Resumo de drivers: {summary_latest}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
