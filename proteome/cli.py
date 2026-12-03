"""Команды подготовки и проверки без обхода пользовательского harness."""
import argparse
import json
import os
from pathlib import Path
from dotenv import load_dotenv
from proteome.rag import RAG, SETTINGS


def main():
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["build_index", "search"])
    parser.add_argument("query", nargs="?", default="Какую функцию выполняет SOD1?")
    args = parser.parse_args()
    rag = RAG(os.getenv("DATA_DIR", "runtime"))
    if args.command == "build_index":
        result = rag.build_index(force=True)
    else:
        rag.build_index()
        result = rag.search(args.query, top_k=SETTINGS["top_k"], threshold=SETTINGS["threshold"])
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
