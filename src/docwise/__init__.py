"""docwise — document Q&A with citations, tenant isolation, evals, MCP."""
from .core import Store, chunk_document, embed, extract_pdf_pages, split_pages
from .answer import ask, verify_citation

__all__ = ["Store", "ask", "verify_citation", "chunk_document", "embed",
           "extract_pdf_pages", "split_pages"]
