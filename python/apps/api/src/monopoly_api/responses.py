"""Compact opt-in JSON views. Keep raw downloads, live streams and ranges separate."""
import gzip

from fastapi import Request
from fastapi.responses import JSONResponse, Response


def view_response(request: Request, data: dict) -> Response:
    headers = {"Vary": "Accept-Encoding", "Cache-Control": "no-store"}
    response = JSONResponse(data, headers=headers)
    encodings = request.headers.get("accept-encoding", "").lower().split(",")
    if len(response.body) > 1024 and any(value.strip() == "gzip" for value in encodings):
        return Response(gzip.compress(response.body, compresslevel=3, mtime=0), media_type="application/json",
                        headers={**headers, "Content-Encoding": "gzip"})
    return response
