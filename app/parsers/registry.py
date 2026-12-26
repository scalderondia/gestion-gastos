from __future__ import annotations

import io

import pdfplumber

from app.parsers.banco_chile import BancoChileCreditParser, BancoChileDebitParser
from app.parsers.base import (
    AnyParsedStatement,
    BaseStatementParser,
    FileFormat,
    PasswordProtectedPDFError,
    StatementContext,
    UnsupportedStatementError,
    is_pdf_password_error,
)
from app.parsers.bci import BCICreditParser, BCIDebitParser
from app.parsers.falabella_cmr import FalabellaCMRParser
from app.parsers.falabella_debit import FalabellaDebitParser
from app.parsers.santander import SantanderCreditParser, SantanderDebitParser


def _infer_file_format(content: bytes, filename: str = "") -> FileFormat:
    lower_name = filename.lower().strip()
    if lower_name.endswith(".csv"):
        return "csv"
    if lower_name.endswith(".pdf") or content.lstrip().startswith(b"%PDF-"):
        return "pdf"
    preview = content[:1024]
    if b";" in preview or b"," in preview or b"\t" in preview:
        return "csv"
    return "pdf"


def _decode_csv_preview(content: bytes, max_bytes: int = 4096) -> str:
    chunk = content[:max_bytes]
    try:
        return chunk.decode("utf-8-sig")
    except UnicodeDecodeError:
        return chunk.decode("latin-1", errors="replace")


class ParserRegistry:
    """Registry managing bank statement parser plugins, detection, and dispatch."""

    def __init__(self) -> None:
        self._parsers: dict[str, BaseStatementParser] = {}

    def register(self, parser: BaseStatementParser, *, replace: bool = False) -> None:
        parser_id = getattr(parser, "parser_id", "").strip()
        if not parser_id:
            raise ValueError("Parser must define a non-empty parser_id.")
        if parser_id in self._parsers and not replace:
            raise ValueError(f"Parser '{parser_id}' is already registered.")
        self._parsers[parser_id] = parser

    def unregister(self, parser_id: str) -> None:
        self._parsers.pop(parser_id, None)

    def get(self, parser_id: str) -> BaseStatementParser:
        if parser_id not in self._parsers:
            raise KeyError(f"Unknown parser_id: '{parser_id}'")
        return self._parsers[parser_id]

    def list_parsers(
        self,
        *,
        bank_id: str | None = None,
        account_type: str | None = None,
        file_format: FileFormat | None = None,
    ) -> list[BaseStatementParser]:
        parsers = list(self._parsers.values())
        if bank_id is not None:
            parsers = [p for p in parsers if p.bank_id == bank_id]
        if account_type is not None:
            parsers = [p for p in parsers if p.account_type == account_type]
        if file_format is not None:
            parsers = [p for p in parsers if file_format in p.supported_formats]
        return sorted(parsers, key=lambda p: (p.priority, p.parser_id))

    def build_context(
        self,
        content: bytes,
        *,
        filename: str = "",
        password: str | None = None,
        file_format: FileFormat | None = None,
    ) -> StatementContext:
        fmt = file_format or _infer_file_format(content, filename)
        if fmt == "csv":
            preview = _decode_csv_preview(content)
            return StatementContext(
                filename=filename,
                content=content,
                file_format="csv",
                first_page_text=None,
                text_preview=preview,
                pdf_read_error=None,
            )

        first_page_text: str | None = None
        pdf_read_error: Exception | None = None
        try:
            with pdfplumber.open(io.BytesIO(content), password=password or "") as pdf:
                first_page_text = (
                    (pdf.pages[0].extract_text(layout=False) or "")
                    if pdf.pages
                    else ""
                )
        except Exception as exc:
            if is_pdf_password_error(exc):
                raise PasswordProtectedPDFError(str(exc)) from exc
            pdf_read_error = exc

        return StatementContext(
            filename=filename,
            content=content,
            file_format="pdf",
            first_page_text=first_page_text,
            text_preview=first_page_text or "",
            pdf_read_error=pdf_read_error,
        )

    def detect(
        self,
        content: bytes,
        *,
        filename: str = "",
        password: str | None = None,
        account_type: str | None = None,
        bank_id: str | None = None,
        parser_id: str | None = None,
        ctx: StatementContext | None = None,
    ) -> BaseStatementParser:
        if parser_id is not None:
            parser = self.get(parser_id)
            fmt = ctx.file_format if ctx is not None else _infer_file_format(content, filename)
            if fmt not in parser.supported_formats:
                raise UnsupportedStatementError(
                    f"Parser '{parser_id}' does not support format '{fmt}'."
                )
            return parser

        resolved_ctx = ctx or self.build_context(content, filename=filename, password=password)
        candidates = self.list_parsers(
            bank_id=bank_id,
            account_type=account_type,
            file_format=resolved_ctx.file_format,
        )

        best_parser: BaseStatementParser | None = None
        best_key: tuple[float, int] | None = None

        for parser in candidates:
            score = float(parser.can_parse(resolved_ctx))
            if score <= 0.0:
                continue
            rank_key = (score, -parser.priority)
            if best_key is None or rank_key > best_key:
                best_key = rank_key
                best_parser = parser

        if best_parser is None:
            raise UnsupportedStatementError(
                "No registered parser matched the uploaded statement."
            )
        return best_parser

    def parse(
        self,
        content: bytes,
        *,
        filename: str = "",
        password: str | None = None,
        account_type: str | None = None,
        bank_id: str | None = None,
        parser_id: str | None = None,
    ) -> tuple[BaseStatementParser, AnyParsedStatement]:
        parser = self.detect(
            content,
            filename=filename,
            password=password,
            account_type=account_type,
            bank_id=bank_id,
            parser_id=parser_id,
        )
        statement = parser.parse(content, password=password, filename=filename)
        return parser, statement


def create_default_registry() -> ParserRegistry:
    """Create a fresh ParserRegistry populated with all built-in bank parsers."""
    registry = ParserRegistry()
    registry.register(FalabellaCMRParser())
    registry.register(FalabellaDebitParser())
    registry.register(BancoChileCreditParser())
    registry.register(BancoChileDebitParser())
    registry.register(SantanderCreditParser())
    registry.register(SantanderDebitParser())
    registry.register(BCICreditParser())
    registry.register(BCIDebitParser())
    return registry


default_registry = create_default_registry()
