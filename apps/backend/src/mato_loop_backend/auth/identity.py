from dataclasses import dataclass


class ExternalAuthenticationError(Exception):
    def __init__(self, code: str = "auth.externalLoginFailed") -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class AuthenticatedIdentity:
    subject: str
    username: str
