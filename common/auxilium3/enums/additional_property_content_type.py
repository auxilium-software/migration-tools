from enum import Enum


class AdditionalPropertyContentType(str, Enum):
    PLAIN_TEXT = "text/plain"

    # MUST match Constants.DataEnumeratorReferenceContentType in the API and ENUM_REF_CONTENT_TYPE in the frontend
    DATA_ENUMERATOR_VALUE_REFERENCE = "application/x-auxilium-data-enumumerator-value-id"
