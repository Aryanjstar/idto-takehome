"""Standard response envelope and error codes shared by every API we expose."""

from fastapi.responses import JSONResponse

HTTP_STATUS = {
    None: 200,
    "NO_MATCH": 200,
    "MALFORMED_REQUEST": 400,
    "SUBMISSION_CONFLICT": 409,
    "REGISTRY_THROTTLED": 429,
    "REGISTRY_FAILURE": 502,
    "REGISTRY_DOWN": 503,
    "REGISTRY_TIMEOUT": 504,
}
SUCCESS_CODES = (None, "NO_MATCH")


def envelope(error_code: str | None, message: str, data: dict | None = None, *,
             billed: bool | None = None, replayed: bool = False) -> JSONResponse:
    if error_code not in HTTP_STATUS:
        raise ValueError(f"unknown error_code {error_code!r}")
    status = "success" if error_code in SUCCESS_CODES else "error"
    body = {
        "status": status,
        "error_code": error_code,
        "message": message,
        "data": data if status == "success" else None,
        "billed": status == "success" if billed is None else billed,
    }
    if replayed:
        body["replayed"] = True
    return JSONResponse(body, status_code=HTTP_STATUS[error_code])
