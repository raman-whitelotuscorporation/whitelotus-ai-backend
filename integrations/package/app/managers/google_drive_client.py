"""Google Drive API v3 client with combined query filters and pagination."""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx
from sharedlib.http_client import GOOGLE_DRIVE_CLIENT, pooled_request_client
from sharedlib.document_extractor import extract_document
from package.app.models.pagination import google_page
from package.app.models.provider_capabilities import CapabilityNotAvailable, clamp_limit, page_result

logger = logging.getLogger(__name__)
_GDRIVE_API = "https://www.googleapis.com/drive/v3"
_FILE_TYPES = {
    "doc": "application/vnd.google-apps.document",
    "document": "application/vnd.google-apps.document",
    "sheet": "application/vnd.google-apps.spreadsheet",
    "spreadsheet": "application/vnd.google-apps.spreadsheet",
    "slide": "application/vnd.google-apps.presentation",
    "slides": "application/vnd.google-apps.presentation",
    "folder": "application/vnd.google-apps.folder",
    "pdf": "application/pdf",
    "image": "__IMAGE_MIME__",
    "video": "__VIDEO_MIME__",
}


async def _get_headers(access_token: str) -> dict:
    return {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}


def _escape_drive_literal(value: str, label: str, max_length: int = 500) -> str:
    value = str(value).strip()
    if not value or len(value) > max_length or any(ord(ch) < 32 for ch in value):
        raise ValueError(f"Invalid Google Drive {label}")
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _drive_datetime(value: str, label: str) -> str:
    value = str(value).strip()
    try:
        if len(value) == 10:
            parsed_date = date.fromisoformat(value)
            return f"{parsed_date.isoformat()}T00:00:00Z"
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{label} must be YYYY-MM-DD or an ISO datetime") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{label} datetime must include a timezone")
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def build_drive_query(
    *, text: str = "", file_type: str = "", modified_after: str = "", modified_before: str = "",
    shared_with_me: bool = False, starred: bool = False, folder_id: str = "", raw_query: str = "",
) -> str:
    """Build Drive query clauses from typed values instead of concatenating raw user syntax."""
    clauses: list[str] = []
    if raw_query:
        # Raw Google Drive q is a separate explicit advanced-search input.
        if len(raw_query) > 2000 or any(ord(ch) < 32 for ch in raw_query):
            raise ValueError("Invalid raw Google Drive query")
        clauses.append(f"({raw_query})")
    if text:
        term = _escape_drive_literal(text, "text query")
        clauses.append(f"(name contains '{term}' or fullText contains '{term}')")
    if file_type:
        kind = str(file_type).lower().strip()
        mime = _FILE_TYPES.get(kind)
        if not mime:
            raise ValueError(f"Unsupported Google Drive file_type: {kind}")
        if mime == "__IMAGE_MIME__":
            image_mimes = ("image/jpeg", "image/png", "image/gif", "image/webp", "image/bmp", "image/tiff", "image/svg+xml", "image/heic")
            clauses.append("(" + " or ".join(f"mimeType = '{item}'" for item in image_mimes) + ")")
        elif mime == "__VIDEO_MIME__":
            video_mimes = ("video/mp4", "video/mpeg", "video/quicktime", "video/x-msvideo", "video/x-matroska", "video/webm", "video/3gpp")
            clauses.append("(" + " or ".join(f"mimeType = '{item}'" for item in video_mimes) + ")")
        else:
            clauses.append(f"mimeType = '{mime}'")
    after = _drive_datetime(modified_after, "modified_after") if modified_after else ""
    before = _drive_datetime(modified_before, "modified_before") if modified_before else ""
    if after and before and after > before:
        raise ValueError("modified_after must not be later than modified_before")
    if after:
        clauses.append(f"modifiedTime > '{after}'")
    if before:
        clauses.append(f"modifiedTime < '{before}'")
    if shared_with_me:
        clauses.append("sharedWithMe")
    if starred:
        clauses.append("starred = true")
    if folder_id:
        parent = _escape_drive_literal(folder_id, "folder_id", max_length=256)
        clauses.append(f"'{parent}' in parents")
    return " and ".join(clauses)


async def resolve_folder_path(access_token: str, folder_path: str) -> str:
    """Resolve an exact slash-delimited Drive folder path to its folder ID.

    Each segment must identify exactly one direct child folder. Ambiguous names
    are rejected rather than choosing an arbitrary folder.
    """
    raw_path = str(folder_path or "").strip()
    if raw_path.startswith("path:"):
        raw_path = raw_path[5:].strip()
    parts = [part.strip() for part in raw_path.strip("/").split("/") if part.strip()]
    if not parts or len(parts) > 20:
        raise ValueError("Google Drive folder path must contain between 1 and 20 folder names")

    parent_id = "root"
    async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=15.0) as client:
        for part in parts:
            escaped = _escape_drive_literal(part, "folder path segment", max_length=255)
            query = (
                f"name = '{escaped}' and mimeType = 'application/vnd.google-apps.folder' "
                f"and trashed = false and '{parent_id}' in parents"
            )
            response = await client.get(
                f"{_GDRIVE_API}/files",
                headers=await _get_headers(access_token),
                params={"q": query, "pageSize": 100, "fields": "nextPageToken,files(id,name,mimeType)"},
            )
            response.raise_for_status()
            folders = [item for item in response.json().get("files", []) if isinstance(item, dict) and item.get("id")]
            if not folders:
                raise ValueError(f"Google Drive folder path was not found at '{part}'")
            if len(folders) > 1 or response.json().get("nextPageToken"):
                raise ValueError(f"Google Drive folder path is ambiguous at '{part}'; use a folder ID")
            parent_id = str(folders[0]["id"])
    return parent_id


async def list_files_page(
    access_token: str, *, query: str = "", text: str = "", file_type: str = "",
    modified_after: str = "", modified_before: str = "", shared_with_me: bool = False,
    starred: bool = False, folder_id: str = "", limit: int = 20, page_token: str = "",
    fields: str = "files(id,name,mimeType,modifiedTime,size,webViewLink,owners,starred,parents)",
    order_by: str = "modifiedTime desc", count_only: bool = False,
) -> dict[str, Any]:
    limit = clamp_limit(limit, default=20, maximum=1000)
    if folder_id and ("/" in folder_id or folder_id.startswith("path:")):
        folder_id = await resolve_folder_path(access_token, folder_id)
    query_expr = build_drive_query(text=text, file_type=file_type, modified_after=modified_after,
                                   modified_before=modified_before, shared_with_me=shared_with_me,
                                   starred=starred, folder_id=folder_id, raw_query=query)
    if count_only:
        # Drive does not return a reliable aggregate count for files.list. Count
        # every page within a bounded scan; publish an exact total only when the
        # provider returns no continuation token before the scan cap.
        page_size = limit
        page_token_count = ""
        count = 0
        pages_scanned = 0
        provider_incomplete = False
        scan_page_cap = 10
        while pages_scanned < scan_page_cap:
            page = await list_files_page(
                access_token, query=query, text=text, file_type=file_type,
                modified_after=modified_after, modified_before=modified_before,
                shared_with_me=shared_with_me, starred=starred, folder_id=folder_id,
                limit=page_size, page_token=page_token_count, fields="nextPageToken,incompleteSearch,files(id)",
                order_by=order_by, count_only=False,
            )
            count += len(page.get("items") or [])
            pages_scanned += 1
            provider_incomplete = provider_incomplete or bool(page.get("incomplete_search"))
            page_token_count = str(page.get("next_page_token") or "")
            if not page_token_count:
                break
        complete = not bool(page_token_count) and not provider_incomplete
        return page_result(
            [], total_known=count if complete else None, next_page_token=None,
            truncated=not complete, count=count, count_complete=complete,
            count_only=True,
            limits_applied={
                "page_size": page_size, "max_pages": scan_page_cap,
                "pages_scanned": pages_scanned, "provider_incomplete_search": provider_incomplete,
            },
            completeness_note=(
                f"Exact count across the completed Drive query: {count} file(s)."
                if complete else
                f"At least {count} file(s) matched; "
                + ("Google Drive marked the search as incomplete. " if provider_incomplete else
                   f"the Drive count scan reached its {scan_page_cap}-page limit. ")
                + "The full matching total is unknown."
            ),
        )
    selected_fields = "nextPageToken," + fields if "nextPageToken" not in fields else fields
    params: dict[str, Any] = {"pageSize": limit, "fields": selected_fields, "orderBy": order_by}
    if query_expr:
        params["q"] = query_expr
    if page_token:
        if len(page_token) > 4096 or any(ord(ch) < 32 for ch in page_token):
            raise ValueError("Invalid Google Drive page_token")
        params["pageToken"] = page_token
    async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=15.0) as client:
        response = await client.get(f"{_GDRIVE_API}/files", headers=await _get_headers(access_token), params=params)
        response.raise_for_status()
        payload = response.json()
    result = google_page(payload, "files")
    result["incomplete_search"] = bool(payload.get("incompleteSearch"))
    result["limits_applied"] = {"limit": limit}
    return result


async def list_files(
    access_token: str, query: str = "", max_results: int = 20,
    fields: str = "files(id,name,mimeType,modifiedTime,size,webViewLink,owners)",
    order_by: str = "modifiedTime desc",
) -> list[dict]:
    return (await list_files_page(access_token, query=query, limit=max_results, fields=fields, order_by=order_by))["items"]


async def get_file(file_id: str, access_token: str,
                   fields: str = "id,name,mimeType,modifiedTime,size,webViewLink,description,owners") -> dict:
    async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=15.0) as client:
        response = await client.get(f"{_GDRIVE_API}/files/{quote(file_id, safe='')}",
                                    headers=await _get_headers(access_token), params={"fields": fields})
        response.raise_for_status()
        return response.json()


async def search_files(query: str, access_token: str, max_results: int = 10) -> list[dict]:
    result = await list_files_page(
        access_token,
        text=query,
        limit=max_results,
        fields="nextPageToken,files(id,name,mimeType,modifiedTime,webViewLink)",
    )
    return result["items"]


async def create_file(body: dict, access_token: str, fields: str = "id,name,mimeType,webViewLink") -> dict:
    async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=15.0) as client:
        response = await client.post(f"{_GDRIVE_API}/files", headers=await _get_headers(access_token),
                                     params={"fields": fields}, json=body)
        response.raise_for_status()
        return response.json()


async def update_file(file_id: str, body: dict, access_token: str,
                      fields: str = "id,name,mimeType,webViewLink,starred") -> dict:
    async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=15.0) as client:
        response = await client.patch(f"{_GDRIVE_API}/files/{quote(file_id, safe='')}",
                                      headers=await _get_headers(access_token), params={"fields": fields}, json=body)
        response.raise_for_status()
        return response.json()


async def update_file_content(
    file_id: str, content: str, access_token: str, mime_type: str = "text/plain",
    fields: str = "id,name,mimeType,webViewLink,modifiedTime",
) -> dict:
    """Replace a file's content (files.update with uploadType=media)."""
    headers = await _get_headers(access_token)
    headers["Content-Type"] = f"{mime_type}; charset=UTF-8"
    async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=30.0) as client:
        response = await client.patch(
            f"https://www.googleapis.com/upload/drive/v3/files/{quote(file_id, safe='')}",
            headers=headers, params={"uploadType": "media", "fields": fields}, content=content.encode("utf-8"),
        )
        response.raise_for_status()
        return response.json()


async def copy_file(file_id: str, body: dict, access_token: str, fields: str = "id,name,mimeType,webViewLink") -> dict:
    async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=15.0) as client:
        response = await client.post(f"{_GDRIVE_API}/files/{quote(file_id, safe='')}/copy",
                                     headers=await _get_headers(access_token), params={"fields": fields}, json=body)
        response.raise_for_status()
        return response.json()


async def move_file(file_id: str, folder_id: str, access_token: str) -> dict:
    async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=15.0) as client:
        meta_response = await client.get(f"{_GDRIVE_API}/files/{quote(file_id, safe='')}",
                                         headers=await _get_headers(access_token), params={"fields": "parents"})
        meta_response.raise_for_status()
        current_parents = ",".join(meta_response.json().get("parents", []))
        response = await client.patch(f"{_GDRIVE_API}/files/{quote(file_id, safe='')}",
                                      headers=await _get_headers(access_token),
                                      params={"addParents": folder_id, "removeParents": current_parents,
                                              "fields": "id,name,parents"})
        response.raise_for_status()
        return response.json()


async def list_permissions_page(file_id: str, access_token: str, limit: int = 100, page_token: str = "") -> dict[str, Any]:
    limit = clamp_limit(limit, default=100, maximum=100)
    params: dict[str, Any] = {"pageSize": limit, "fields": "nextPageToken,permissions(id,type,role,emailAddress,displayName)",
                              "supportsAllDrives": "true"}
    if page_token:
        if len(page_token) > 4096:
            raise ValueError("Invalid Google Drive permission page_token")
        params["pageToken"] = page_token
    async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=15.0) as client:
        response = await client.get(f"{_GDRIVE_API}/files/{quote(file_id, safe='')}/permissions",
                                    headers=await _get_headers(access_token), params=params)
        response.raise_for_status()
        payload = response.json()
    return google_page(payload, "permissions")


async def list_permissions(file_id: str, access_token: str) -> list[dict]:
    return (await list_permissions_page(file_id, access_token))["items"]


async def create_permission(file_id: str, body: dict, access_token: str, send_notification: bool = False) -> dict:
    async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=15.0) as client:
        response = await client.post(f"{_GDRIVE_API}/files/{quote(file_id, safe='')}/permissions",
                                     headers=await _get_headers(access_token),
                                     params={"sendNotificationEmail": str(send_notification).lower(),
                                             "supportsAllDrives": "true"}, json=body)
        response.raise_for_status()
        return response.json()


async def delete_permission(file_id: str, permission_id: str, access_token: str) -> dict:
    async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=15.0) as client:
        response = await client.delete(f"{_GDRIVE_API}/files/{quote(file_id, safe='')}/permissions/{quote(permission_id, safe='')}",
                                       headers=await _get_headers(access_token),
                                       params={"supportsAllDrives": "true"})
        response.raise_for_status()
        return {"deleted": permission_id}


# MIME types that can be exported/downloaded as text
_EXPORT_MIME: dict[str, str] = {
    "application/vnd.google-apps.document":     "text/plain",
    "application/vnd.google-apps.spreadsheet":  "text/csv",
    "application/vnd.google-apps.presentation": "text/plain",
}
_READABLE_MIME_PREFIXES = ("text/", "application/json", "application/csv")
_TRUNCATION_MARKER = "\n\n[... content truncated ...]\n"


async def read_file_content(
    file_id: str, access_token: str, max_chars: int = 20_000,
) -> dict[str, Any]:
    """Read Google Workspace exports, text files, and supported Office/PDF files."""
    max_chars = max(1, min(int(max_chars), 100_000))
    max_download_bytes = 10_000_000
    meta = await get_file(
        file_id, access_token,
        fields="id,name,mimeType,size,webViewLink,exportLinks",
    )
    mime = meta.get("mimeType", "")
    name = meta.get("name", "")
    url = meta.get("webViewLink", "")
    headers = await _get_headers(access_token)
    dl_headers = {"Authorization": headers["Authorization"]}

    # Google Workspace types: preserve the existing export behavior.
    if mime in _EXPORT_MIME:
        export_mime = _EXPORT_MIME[mime]
        async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=30.0) as client:
            response = await client.get(
                f"{_GDRIVE_API}/files/{quote(file_id, safe='')}/export",
                headers=dl_headers,
                params={"mimeType": export_mime},
            )
            response.raise_for_status()
            content = response.text
        truncated = len(content) > max_chars
        return {
            "content": content[:max_chars] + (_TRUNCATION_MARKER if truncated else ""),
            "truncated": truncated, "mime_type": mime, "export_mime": export_mime,
            "name": name, "url": url, "content_trust": "untrusted",
        }

    # Native text formats continue to use the direct media download.
    if any(mime.startswith(prefix) for prefix in _READABLE_MIME_PREFIXES) or mime in (
        "application/x-yaml", "application/yaml",
    ):
        size = meta.get("size")
        if size and int(size) > max_download_bytes:
            return {
                "unsupported": True,
                "reason": f"File is too large to read here (maximum 10 MB). Open it directly: {url}",
                "mime_type": mime, "name": name, "url": url,
            }
        async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=30.0) as client:
            response = await client.get(
                f"{_GDRIVE_API}/files/{quote(file_id, safe='')}",
                headers=dl_headers, params={"alt": "media"},
            )
            response.raise_for_status()
            raw = response.content
        if len(raw) > max_download_bytes:
            return {"unsupported": True, "reason": "File exceeds the 10 MB download limit.",
                    "mime_type": mime, "name": name, "url": url}
        # Decode text through the shared extractor to retain safe format handling.
        filename = name or "download.txt"
        try:
            extracted = extract_document(raw, filename)
            content = extracted.text
        except ValueError:
            content = raw.decode("utf-8-sig", errors="replace")
        truncated = len(content) > max_chars
        return {
            "content": content[:max_chars] + (_TRUNCATION_MARKER if truncated else ""),
            "truncated": truncated, "mime_type": mime, "name": name, "url": url,
            "content_trust": "untrusted",
        }

    office_extensions = {
        "application/pdf": ".pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
        "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
        "image/bmp": ".bmp", "image/tiff": ".tiff",
    }
    extension = office_extensions.get(mime)
    if extension:
        size = meta.get("size")
        if size and int(size) > max_download_bytes:
            return {
                "unsupported": True,
                "reason": f"File is too large to extract here (maximum 10 MB). Open it directly: {url}",
                "mime_type": mime, "name": name, "url": url,
            }
        async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=30.0) as client:
            response = await client.get(
                f"{_GDRIVE_API}/files/{quote(file_id, safe='')}",
                headers=dl_headers, params={"alt": "media"},
            )
            response.raise_for_status()
            raw = response.content
        if len(raw) > max_download_bytes:
            return {"unsupported": True, "reason": "File exceeds the 10 MB extraction limit.",
                    "mime_type": mime, "name": name, "url": url}
        filename = name if str(name).lower().endswith(extension) else f"{name or 'drive-file'}{extension}"
        try:
            extracted = extract_document(raw, filename)
        except ValueError as exc:
            reason = str(exc)
            if "ocr is unavailable" in reason.lower():
                reason = (
                    "This file contains scanned pages or images, but OCR dependencies are not installed. "
                    "Install the optional OCR dependencies (Pillow, pytesseract and Tesseract; PyMuPDF for scanned PDF pages) "
                    "or provide a text-based version."
                )
            return {"unsupported": True, "reason": reason, "mime_type": mime, "name": name, "url": url}

        anchored: list[str] = []
        for segment in extracted.segments:
            segment_text = str(segment.get("text", "")).strip()
            metadata = segment.get("metadata") or {}
            element = metadata.get("element")
            if not segment_text:
                continue
            if metadata.get("page") and not segment_text.startswith("[Page "):
                segment_text = f"[Page {metadata['page']}] {segment_text}"
            elif metadata.get("sheet") and not segment_text.startswith("[Sheet:"):
                segment_text = f"[Sheet: {metadata['sheet']}] {segment_text}"
            elif metadata.get("slide") and not segment_text.startswith("[Slide ") and element != "speaker_notes":
                segment_text = f"[Slide {metadata['slide']}] {segment_text}"
            anchored.append(segment_text)
        content = "\n\n".join(anchored) if anchored else extracted.text
        truncated = len(content) > max_chars
        if truncated:
            content = content[:max_chars] + _TRUNCATION_MARKER
        return {
            "content": content,
            "truncated": truncated,
            "mime_type": mime,
            "name": name,
            "url": url,
            "file_type": extracted.file_type,
            "anchors_available": bool(anchored),
            "content_trust": "untrusted",
            "completeness_note": (
                f"Only the first {max_chars:,} characters were extracted; remaining file content was omitted."
                if truncated else ""
            ),
        }

    if str(mime).startswith("image/"):
        return {
            "unsupported": True,
            "reason": (
                f"Image format '{mime}' is not supported by the configured OCR extractor. "
                f"Convert it to PNG or JPEG and ensure Pillow, pytesseract, and Tesseract are installed. Open it directly: {url}"
            ),
            "mime_type": mime, "name": name, "url": url,
        }
    return {
        "unsupported": True,
        "reason": f"Content of type '{mime}' cannot be read as text. Open it directly: {url}",
        "mime_type": mime, "name": name, "url": url,
    }


async def read_spreadsheet_range(
    spreadsheet_id: str, sheet: str, a1_range: str, access_token: str,
) -> dict[str, Any]:
    """Read an explicit Google Sheets A1 range using existing Drive read-only scope."""
    sheet_name = str(sheet or "").strip()
    a1 = str(a1_range or "").strip()
    if not sheet_name or len(sheet_name) > 200 or any(ord(ch) < 32 for ch in sheet_name):
        raise ValueError("A valid sheet name is required")
    if not re.fullmatch(r"\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6}(?::\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6})?", a1):
        raise ValueError("range must be a bounded A1 range such as A1:D20")
    quoted_sheet = "'" + sheet_name.replace("'", "''") + "'"
    requested_range = f"{quoted_sheet}!{a1}"
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{quote(spreadsheet_id, safe='')}/values/{quote(requested_range, safe='')}"
    async with pooled_request_client(GOOGLE_DRIVE_CLIENT, timeout=20.0) as client:
        response = await client.get(url, headers=await _get_headers(access_token), params={"majorDimension": "ROWS"})
        response.raise_for_status()
        payload = response.json()
    rows = payload.get("values", []) or []
    row_match = re.search(r"\$?[A-Za-z]{1,3}\$?([1-9][0-9]*)", a1)
    first_row = int(row_match.group(1)) if row_match else 1
    return page_result(
        [{"row_index": first_row + index, "values": row} for index, row in enumerate(rows)],
        total_known=len(rows), next_page_token=None, truncated=False,
        range=payload.get("range", requested_range), major_dimension=payload.get("majorDimension", "ROWS"),
        content_trust="untrusted",
    )
