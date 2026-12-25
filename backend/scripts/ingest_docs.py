"""命令行批量导入文档脚本

用法:
    python scripts/ingest_docs.py --path ./examples
    python scripts/ingest_docs.py --path ./docs --collection tech_kb
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 让脚本能从项目根目录运行
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.core.rag_engine import RAGEngine  # noqa: E402
from app.utils.logger import logger  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="SmartKB 文档批量导入工具")
    parser.add_argument(
        "--path", required=True, help="文档路径 (文件或目录)"
    )
    parser.add_argument(
        "--collection",
        default=None,
        help="知识库名 (默认使用配置中的 default_collection)",
    )
    parser.add_argument(
        "--no-recursive", action="store_true", help="目录模式下不递归"
    )
    args = parser.parse_args()

    target = Path(args.path)
    if not target.exists():
        logger.error(f"路径不存在: {target}")
        sys.exit(1)

    engine = RAGEngine()

    if target.is_file():
        result = engine.ingest_file(target, collection=args.collection)
        print(_format(result))
    else:
        results = engine.ingest_directory(
            target,
            collection=args.collection,
            recursive=not args.no_recursive,
        )
        for r in results:
            print(_format(r))
        ok = sum(1 for r in results if r.success)
        print(f"\n汇总: 成功 {ok} / 总计 {len(results)}")


def _format(r) -> str:
    icon = "✅" if r.success else "❌"
    base = f"{icon} {r.filename} → {r.collection} ({r.num_chunks} chunks)"
    if not r.success and r.error:
        base += f"  错误: {r.error}"
    return base


if __name__ == "__main__":
    main()
