class AppError(Exception):
    """可以安全回傳給前端的錯誤（狀態碼 + 訊息 + 選用結構化欄位）。"""

    def __init__(self, status_code: int, message: str, data: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.data = data
