from datetime import UTC, datetime
from os import getenv

from boto3 import Session
from botocore.exceptions import ClientError

from .. import APP_NAME, log
from ..creds import Creds  # type: ignore

_region = None
_akid = None
_role_arn = None
_sts_client = None
_boto_session: Session = None  # type: ignore
_boto_session_expiry: datetime = None  # type: ignore

_creds = None  # type: ignore


def get_boto_session() -> Session:
    global _region, _akid, _role_arn, _sts_client, _boto_session, _boto_session_expiry, _creds
    if _creds is None:
        creds = Creds()  # type: ignore
        creds.validate_creds()  # type: ignore
        _creds = creds
    if _region is None:
        _region = _creds.get_creds(f"AWS.{APP_NAME}/AWS_REGION")
    if _akid is None:
        _akid = _creds.get_creds(f"AWS.{APP_NAME}/AWS_ACCESS_KEY_ID")
    if _role_arn is None:
        _role_arn = _creds.get_creds(f"AWS.{APP_NAME}/AWS_ROLE_ARN")

    refresh_boto_session = False
    if _boto_session is None or _boto_session_expiry <= datetime.now(UTC):
        refresh_boto_session = True

    role_session_name = getenv("AWS_ROLE_SESSION_NAME", f"{APP_NAME}-session")
    if not refresh_boto_session and _boto_session is not None:
        log.debug(
            "Using existing role session",
            extra={
                "role_session_name": role_session_name,
                "session_expiry": str(_boto_session_expiry),
            },
        )
        return _boto_session

    assume_role_response = None
    try:
        if _sts_client is None:
            log.debug(
                "Creating AWS STS session",
                extra={"access_key_hint": f"{_akid[:5]}...{_akid[-5:]}", "region": _region},
            )
            sak = _creds.get_creds(f"AWS.{APP_NAME}/AWS_SECRET_ACCESS_KEY")
            temp_session = Session(
                aws_access_key_id=_akid, aws_secret_access_key=sak, region_name=_region
            )
            _sts_client = temp_session.client("sts")
        log.debug(
            "Assuming AWS role",
            extra={
                "role_arn": _role_arn,
                "region": _region,
                "role_session_name": role_session_name,
            },
        )
        assume_role_response = _sts_client.assume_role(
            RoleArn=_role_arn, RoleSessionName=role_session_name
        )
    except ClientError:
        log.debug("Failed to assume role", extra={"role_arn": _role_arn}, exc_info=True)
        raise

    if assume_role_response is None:
        raise AssertionError(f"No session token returned for STS call to assume role {_role_arn}")

    credentials = assume_role_response["Credentials"]
    _boto_session_expiry = credentials["Expiration"]
    log.debug(
        "Creating Boto session with expiration",
        extra={"session_expiry": str(_boto_session_expiry)},
    )
    _boto_session = Session(
        aws_access_key_id=credentials["AccessKeyId"],
        aws_secret_access_key=credentials["SecretAccessKey"],
        aws_session_token=credentials["SessionToken"],
        region_name=_region,
    )
    return _boto_session
