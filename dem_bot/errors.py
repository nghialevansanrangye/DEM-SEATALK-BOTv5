"""Safe remote-operation diagnostics shared by API-facing workflows."""


class RemoteOperationError(ValueError):
    def __init__(self, message, *, definitive_rejection=False, http_status=None, retcode=None):
        super().__init__(message)
        self.definitive_rejection = definitive_rejection
        self.http_status = http_status
        self.retcode = retcode
