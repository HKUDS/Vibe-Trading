"""Parser registration for research-related command families."""
from __future__ import annotations
import argparse

def register(subparsers: argparse._SubParsersAction) -> None:
    """Register the alpha, research-lab, project, playbook and paper account commands.

    Args:
        subparsers: Parent subparser collection to extend with the research command families.
    """
    from src.factors.cli_handlers import add_subparser as add_alpha
    from src.research_lab.cli import add_subparser as add_lab
    from cli.commands.project import add_subparser as add_project
    from cli.commands.research_playbook import add_subparser as add_playbook
    from cli.commands.paper_trade import add_parser as add_paper
    add_alpha(subparsers)
    add_lab(subparsers)
    add_project(subparsers)
    add_playbook(subparsers)
    add_paper(subparsers)
