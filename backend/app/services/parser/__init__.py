from zipfile import BadZipFile

from docx.opc.exceptions import PackageNotFoundError
from lxml.etree import XMLSyntaxError
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfminer.pdfparser import PDFSyntaxError
from pdfplumber.utils.exceptions import PdfminerException

from app.core.errors import APIError
from app.services.parser.office import docx_blocks, markdown_blocks
from app.services.parser.pdf import pdf_blocks


def parse_document(ext: str, data: bytes):
    readers = {"md": markdown_blocks, "docx": docx_blocks, "pdf": pdf_blocks}
    if ext not in readers:
        raise APIError(422, "VALIDATION_ERROR", "支持 Markdown、DOCX 和 PDF 文件")
    try:
        blocks = list(readers[ext](data))
    except (
        UnicodeError,
        BadZipFile,
        PackageNotFoundError,
        KeyError,
        XMLSyntaxError,
        PDFSyntaxError,
        PdfminerException,
        PDFPasswordIncorrect,
        ValueError,
    ) as exc:
        raise APIError(422, "VALIDATION_ERROR", "无法解析此文档") from exc
    if not blocks:
        raise APIError(422, "VALIDATION_ERROR", "文档中没有可提取的文本")
    return blocks
