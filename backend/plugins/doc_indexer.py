from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from .. import db
from ..config import PROJECT_ROOT, load_config
from ..utils import normalize_path, now_iso

logger = logging.getLogger("toppage.knowledge")

DEFAULT_ALLOWED_EXTS = (".md", ".txt", ".pdf", ".docx")
DEFAULT_IGNORE_DIRS = (".git", "node_modules", "__pycache__", ".venv", "dist", "build")
DEFAULT_MAX_FILE_SIZE_MB = 20.0
DEFAULT_CHUNK_SIZE = 1200
DEFAULT_REPORTS_DIR = "data/reports"


def get_knowledge_config(config: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = config if config is not None else load_config()
    kcfg = cfg.get("knowledge", {}) or {}
    raw_exts = kcfg.get("allowed_exts") or DEFAULT_ALLOWED_EXTS
    allowed_exts = {
        ext.lower() if str(ext).startswith(".") else f".{str(ext).lower()}"
        for ext in raw_exts
        if str(ext).strip()
    }
    return {
        "enabled": bool(kcfg.get("enabled", True)),
        "local_roots": [str(root) for root in (kcfg.get("local_roots") or []) if str(root).strip()],
        "allowed_exts": allowed_exts or set(DEFAULT_ALLOWED_EXTS),
        "ignore_dirs": set(kcfg.get("ignore_dirs") or DEFAULT_IGNORE_DIRS),
        "max_file_size_mb": float(kcfg.get("max_file_size_mb", DEFAULT_MAX_FILE_SIZE_MB)),
        "chunk_size": max(100, int(kcfg.get("chunk_size", DEFAULT_CHUNK_SIZE))),
        "reports_dir": str(kcfg.get("reports_dir", DEFAULT_REPORTS_DIR)),
    }


def get_reports_dir(config: dict[str, Any] | None = None) -> Path:
    raw = get_knowledge_config(config)["reports_dir"]
    path = Path(raw)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


def _read_text_file(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _split_chunks(text: str, chunk_size: int) -> list[str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []
    chunks: list[str] = []
    cursor = 0
    length = len(normalized)
    while cursor < length:
        end = min(cursor + chunk_size, length)
        piece = normalized[cursor:end].strip()
        if piece:
            chunks.append(piece)
        cursor = end
    return chunks


def _extract_pdf_pages(path: Path) -> list[tuple[int, str]]:
    try:
        import pymupdf
    except ImportError:  # 兼容旧版 PyMuPDF
        import fitz as pymupdf  # type: ignore[no-redef]
    pages: list[tuple[int, str]] = []
    with pymupdf.open(str(path)) as document:
        for page_number, page in enumerate(document, start=1):
            text = (page.get_text("text") or "").strip()
            if text:
                pages.append((page_number, text))
    return pages


def _extract_docx_text(path: Path) -> str:
    from docx import Document

    document = Document(str(path))
    lines: list[str] = []
    for paragraph in document.paragraphs:
        text = (paragraph.text or "").strip()
        if text:
            lines.append(text)
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            line = " | ".join(cell for cell in cells if cell)
            if line:
                lines.append(line)
    return "\n".join(lines)


def extract_chunks(path: Path, chunk_size: int = DEFAULT_CHUNK_SIZE) -> list[dict[str, str]]:
    """按扩展名路由抽取文档文本并切分为带定位标的块。"""
    suffix = path.suffix.lower()
    chunks: list[dict[str, str]] = []
    if suffix in (".md", ".txt"):
        text = _read_text_file(path)
        for index, piece in enumerate(_split_chunks(text, chunk_size), start=1):
            chunks.append({"locator": f"段 {index}", "content": piece})
    elif suffix == ".pdf":
        for page_number, text in _extract_pdf_pages(path):
            for piece in _split_chunks(text, chunk_size):
                chunks.append({"locator": f"P.{page_number}", "content": piece})
    elif suffix == ".docx":
        text = _extract_docx_text(path)
        for index, piece in enumerate(_split_chunks(text, chunk_size), start=1):
            chunks.append({"locator": f"段 {index}", "content": piece})
    else:
        raise ValueError(f"不支持的文档格式: {suffix}")
    return chunks


def delete_doc_index(conn, doc_id: int) -> None:
    """移除文档索引：先清 FTS，再删分块与文档记录，绝不触碰磁盘原文件。"""
    chunk_rows = conn.execute(
        "SELECT id FROM doc_chunks WHERE doc_id = ?",
        (doc_id,),
    ).fetchall()
    for row in chunk_rows:
        db.delete_fts(conn, "doc_chunk", row["id"])
    conn.execute("DELETE FROM doc_chunks WHERE doc_id = ?", (doc_id,))
    conn.execute("DELETE FROM knowledge_docs WHERE id = ?", (doc_id,))


def _iter_candidate_files(
    roots: list[str],
    allowed_exts: set[str],
    ignore_dirs: set[str],
):
    ignore_lower = {name.lower() for name in ignore_dirs}
    seen: set[str] = set()
    for raw_root in roots:
        root = Path(raw_root)
        if not root.is_absolute():
            root = PROJECT_ROOT / root
        if not root.is_dir():
            continue
        root = root.resolve()
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                name
                for name in dirnames
                if not name.startswith(".") and name.lower() not in ignore_lower
            )
            for filename in sorted(filenames):
                candidate = Path(dirpath) / filename
                if candidate.suffix.lower() not in allowed_exts:
                    continue
                resolved = candidate.resolve()
                key = str(resolved).lower() if os.name == "nt" else str(resolved)
                if key in seen:
                    continue
                seen.add(key)
                yield resolved


def _index_local_file(
    conn,
    file_path: Path,
    path_str: str,
    file_stat: os.stat_result,
    chunks: list[dict[str, str]],
    now: str,
    existing_id: int | None,
) -> int:
    if existing_id is not None:
        delete_doc_index(conn, existing_id)
    title = file_path.name
    source_meta = json.dumps({"ext": file_path.suffix.lower()}, ensure_ascii=False)
    cursor = conn.execute(
        """
        INSERT INTO knowledge_docs (
            doc_type, title, path, source_meta, mtime, file_size, chunk_count, updated_at
        )
        VALUES ('local_doc', ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            title,
            path_str,
            source_meta,
            file_stat.st_mtime,
            file_stat.st_size,
            len(chunks),
            now,
        ),
    )
    doc_id = int(cursor.lastrowid)
    for chunk_index, chunk in enumerate(chunks):
        chunk_cursor = conn.execute(
            """
            INSERT INTO doc_chunks (doc_id, chunk_index, locator, content)
            VALUES (?, ?, ?, ?)
            """,
            (doc_id, chunk_index, chunk["locator"], chunk["content"]),
        )
        chunk_id = int(chunk_cursor.lastrowid)
        db.upsert_fts(conn, "doc_chunk", chunk_id, title, chunk["content"])
    return len(chunks)


def index_generated_doc(
    conn,
    file_path: Path,
    doc_type: str,
    title: str,
    content: str,
    source_meta: dict[str, Any],
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> tuple[int, int]:
    """把落盘生成的报告/对比表写入知识库并同步 FTS（同路径覆盖旧索引）。"""
    path_str = normalize_path(file_path)
    existing = conn.execute(
        "SELECT id FROM knowledge_docs WHERE path = ?",
        (path_str,),
    ).fetchone()
    if existing is not None:
        delete_doc_index(conn, int(existing["id"]))
    chunks = [
        {"locator": f"段 {index}", "content": piece}
        for index, piece in enumerate(_split_chunks(content, chunk_size), start=1)
    ]
    file_stat = file_path.stat()
    now = now_iso()
    cursor = conn.execute(
        """
        INSERT INTO knowledge_docs (
            doc_type, title, path, source_meta, mtime, file_size, chunk_count, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            doc_type,
            title,
            path_str,
            json.dumps(source_meta, ensure_ascii=False),
            file_stat.st_mtime,
            file_stat.st_size,
            len(chunks),
            now,
        ),
    )
    doc_id = int(cursor.lastrowid)
    for chunk_index, chunk in enumerate(chunks):
        chunk_cursor = conn.execute(
            """
            INSERT INTO doc_chunks (doc_id, chunk_index, locator, content)
            VALUES (?, ?, ?, ?)
            """,
            (doc_id, chunk_index, chunk["locator"], chunk["content"]),
        )
        chunk_id = int(chunk_cursor.lastrowid)
        db.upsert_fts(conn, "doc_chunk", chunk_id, title, chunk["content"])
    return doc_id, len(chunks)


def scan(
    config: dict[str, Any] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    cfg = get_knowledge_config(config)
    started_at = time.perf_counter()
    stats: dict[str, Any] = {
        "added": 0,
        "updated": 0,
        "skipped": 0,
        "removed": 0,
        "chunks_indexed": 0,
        "failed": 0,
        "duration_ms": 0.0,
    }
    if not cfg["enabled"]:
        stats["disabled"] = True
        stats["duration_ms"] = round((time.perf_counter() - started_at) * 1000, 2)
        return stats

    max_bytes = int(cfg["max_file_size_mb"] * 1024 * 1024)
    now = now_iso()
    db.init_db(db_path)

    # 先在只读快照里拿到已有索引状态，随后把耗时解析全部放在事务之外完成
    with db.session(db_path) as conn:
        existing_rows = {
            row["path"]: row
            for row in conn.execute(
                "SELECT id, path, doc_type, mtime, file_size FROM knowledge_docs"
            ).fetchall()
        }

    planned: list[tuple[Path, str, os.stat_result, list[dict[str, str]], bool]] = []
    for file_path in _iter_candidate_files(
        cfg["local_roots"],
        cfg["allowed_exts"],
        cfg["ignore_dirs"],
    ):
        path_str = normalize_path(file_path)
        try:
            file_stat = file_path.stat()
        except OSError:
            continue
        if file_stat.st_size > max_bytes:
            logger.warning(
                "跳过超限文档（%.2f MB > %.2f MB）：%s",
                file_stat.st_size / 1024 / 1024,
                cfg["max_file_size_mb"],
                path_str,
            )
            stats["skipped"] += 1
            continue
        existing = existing_rows.get(path_str)
        if (
            existing is not None
            and float(existing["mtime"]) == file_stat.st_mtime
            and int(existing["file_size"]) == file_stat.st_size
        ):
            stats["skipped"] += 1
            continue
        try:
            chunks = extract_chunks(file_path, cfg["chunk_size"])
        except Exception as exc:  # 单文件损坏不阻塞整批扫描
            logger.warning("抽取文档失败 %s: %s", path_str, exc)
            stats["failed"] += 1
            continue
        planned.append((file_path, path_str, file_stat, chunks, existing is not None))

    planned_paths = {item[1] for item in planned}
    missing_ids = [
        int(row["id"])
        for row in existing_rows.values()
        if row["doc_type"] == "local_doc"
        and row["path"] not in planned_paths
        and not Path(row["path"]).exists()
    ]

    # 解析完成后开启短写事务批量落库，避免长时间阻塞剪贴板等其他写入
    with db.session(db_path) as conn:
        with db.transaction(conn):
            for file_path, path_str, file_stat, chunks, had_existing in planned:
                current = conn.execute(
                    "SELECT id FROM knowledge_docs WHERE path = ?",
                    (path_str,),
                ).fetchone()
                current_id = int(current["id"]) if current is not None else None
                chunk_count = _index_local_file(
                    conn,
                    file_path,
                    path_str,
                    file_stat,
                    chunks,
                    now,
                    current_id,
                )
                stats["chunks_indexed"] += chunk_count
                if had_existing or current_id is not None:
                    stats["updated"] += 1
                else:
                    stats["added"] += 1
            for doc_id in missing_ids:
                delete_doc_index(conn, doc_id)
            stats["removed"] = len(missing_ids)
    stats["duration_ms"] = round((time.perf_counter() - started_at) * 1000, 2)
    return stats
