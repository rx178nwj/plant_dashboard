from flask import jsonify


class ApiError(Exception):
    """API v1 のエラー。`{error: {code, message}}` の形で返す。"""

    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def error_response(status, code, message):
    return jsonify({'error': {'code': code, 'message': message}}), status


def bad_request(message):
    return ApiError(400, 'bad_request', message)


def not_found(message):
    return ApiError(404, 'not_found', message)
