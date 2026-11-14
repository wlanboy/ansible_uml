"""Kommandozeile: Mermaid-Diagramm ohne Webserver erzeugen (z. B. für CI und Doku)."""

import argparse
import logging
import sys

from ansible_uml.mermaid import LAYOUTS, DiagramOptions, generate_diagram
from ansible_uml.parser import parse_all
from ansible_uml.scanner import (
    RepoCache,
    find_inventories,
    find_playbooks,
    resolve_repo,
    resolve_selection,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ansible-uml",
        description="Erzeugt ein Mermaid-Diagramm aus einem Ansible-Repository.",
    )
    parser.add_argument("repo", help="lokaler Pfad oder Git-URL")
    parser.add_argument("-o", "--output", help="Ausgabedatei (.mmd); ohne Angabe stdout")
    parser.add_argument("-b", "--branch", default="", help="Branch oder Tag beim Klonen")
    parser.add_argument("-l", "--layout", choices=LAYOUTS, default="LR")
    parser.add_argument(
        "-i", "--inventory", action="append", default=None,
        help="Inventory relativ zum Repo (mehrfach möglich); Standard: alle gefundenen",
    )
    parser.add_argument(
        "-p", "--playbook", action="append", default=None,
        help="Playbook relativ zum Repo (mehrfach möglich); Standard: alle gefundenen",
    )
    for name in ("hosts", "tasks", "handlers", "tags", "become"):
        parser.add_argument(f"--no-{name}", action="store_true", help=f"{name} ausblenden")
    parser.add_argument("-v", "--verbose", action="store_true", help="ausführliches Logging")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, stream=sys.stderr)

    cache = RepoCache()
    try:
        repo_path = resolve_repo(args.repo, cache, args.branch)
        inventories = (
            resolve_selection(args.inventory, repo_path) if args.inventory
            else find_inventories(repo_path)
        )
        playbooks = (
            resolve_selection(args.playbook, repo_path) if args.playbook
            else find_playbooks(repo_path)
        )
        if not inventories and not playbooks:
            print("Keine Inventories oder Playbooks gefunden.", file=sys.stderr)
            return 1

        options = DiagramOptions(
            show_hosts=not args.no_hosts,
            show_tasks=not args.no_tasks,
            show_handlers=not args.no_handlers,
            show_tags=not args.no_tags,
            show_become=not args.no_become,
        )
        diagram = generate_diagram(parse_all(inventories, playbooks, repo_path), args.layout, repo_path, options)
    except Exception as e:  # noqa: BLE001 - CLI meldet jeden Fehler als Text
        print(f"Fehler: {e}", file=sys.stderr)
        return 1
    finally:
        cache.cleanup()

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(diagram + "\n")
    else:
        print(diagram)
    return 0
