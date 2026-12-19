class QuoteDeskError(Exception):
    """Base error for actionable application failures."""


class ConfigurationError(QuoteDeskError):
    pass


class ReferenceDataError(QuoteDeskError):
    pass


class SourceReadError(QuoteDeskError):
    pass


class SchemaError(QuoteDeskError):
    pass


class OutputWriteError(QuoteDeskError):
    pass
