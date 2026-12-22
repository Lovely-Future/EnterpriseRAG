from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


class APIError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message


def install_errors(app: FastAPI):
    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        code, message = {
            404: ("NOT_FOUND", "资源不存在"),
            405: ("METHOD_NOT_ALLOWED", "请求方法不支持"),
        }.get(exc.status_code, ("VALIDATION_ERROR", "请求无效"))
        return JSONResponse(
            status_code=exc.status_code,
            headers=exc.headers,
            content={"code": code, "message": message, "detail": {}},
        )

    @app.exception_handler(Exception)
    async def server_error(request: Request, exc: Exception):
        return JSONResponse(
            status_code=500, content={"code": "INTERNAL_ERROR", "message": "服务暂时不可用", "detail": {}}
        )

    @app.exception_handler(APIError)
    async def api_error(request: Request, exc: APIError):
        return JSONResponse(
            status_code=exc.status, content={"code": exc.code, "message": exc.message, "detail": {}}
        )

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        fields = [{"loc": error["loc"], "type": error["type"]} for error in exc.errors()]
        return JSONResponse(
            status_code=422,
            content={"code": "VALIDATION_ERROR", "message": "请求字段有误", "detail": {"fields": fields}},
        )
