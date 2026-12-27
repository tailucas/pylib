import asyncio
import logging
from logging import Logger
from os import getenv, path

APP_NAME = getenv("APP_NAME", "test")
log: Logger = logging.getLogger(APP_NAME)


CONTAINER_SECRETS_PATH = "/run/secrets"
OP_CONNECT_HOST_VAR = "OP_CONNECT_HOST"
OP_VAULT_VAR = "OP_VAULT"
OP_CONNECT_TOKEN_VAR = "OP_CONNECT_TOKEN"
OP_SERVICE_ACCOUNT_TOKEN_VAR = "OP_SERVICE_ACCOUNT_TOKEN"


def get_secret_or_env(var_name: str) -> str | None:
    secret_file = path.join(CONTAINER_SECRETS_PATH, var_name.lower())
    if path.isfile(secret_file):
        with open(secret_file) as f:
            log.debug(
                "Reading secret from container secrets",
                extra={"var_name": var_name, "secret_file": secret_file},
            )
            return f.read().strip()
    log.debug("Reading secret from environment variable", extra={"var_name": var_name})
    return getenv(var_name)


class Creds:
    def __init__(self, use_connect_client: bool = True, use_service_client: bool = True):
        self.op_connect_host: str = getenv(OP_CONNECT_HOST_VAR)  # type: ignore
        creds_use_connect_client = getenv(
            "CREDS_USE_CONNECT_CLIENT", str(use_connect_client)
        ).lower() in (
            "true",
            "1",
            "t",
        )
        creds_use_service_client = getenv(
            "CREDS_USE_SERVICE_CLIENT", str(use_service_client)
        ).lower() in (
            "true",
            "1",
            "t",
        )
        self.connect_client = None  # type: ignore
        self.service_client = None  # type: ignore
        self.op_vault: str | None = get_secret_or_env(OP_VAULT_VAR)
        if self.op_vault is None:
            log.debug(
                "Secret is not set in environment or container secrets",
                extra={"var_name": OP_VAULT_VAR},
            )
        op_connect_token: str | None = get_secret_or_env(OP_CONNECT_TOKEN_VAR)
        if creds_use_connect_client and self.op_connect_host and op_connect_token:
            from onepasswordconnectsdk.client import Client as ConnectClient
            from onepasswordconnectsdk.client import new_client

            self.connect_client: ConnectClient = new_client(  # type: ignore[no-redef]
                url=self.op_connect_host,
                token=op_connect_token,
                is_async=False,
            )
        service_account_token: str | None = get_secret_or_env(OP_SERVICE_ACCOUNT_TOKEN_VAR)
        if creds_use_service_client and service_account_token:
            from onepassword import Client as ServiceClient

            self.service_client: ServiceClient = asyncio.run(  # type: ignore[no-redef]
                ServiceClient.authenticate(
                    auth=service_account_token,
                    integration_name=APP_NAME,
                    integration_version="v1.0.0",
                )
            )

    def validate_creds(self, assertion_check=False):
        if self.connect_client:
            from onepasswordconnectsdk.models import Vault

            creds_vaults: list[Vault] = self.connect_client.get_vaults()
            vault_found = False
            for vault in creds_vaults:
                log.debug(
                    "Credential vault on 1Password server",
                    extra={
                        "server": self.op_connect_host,
                        "vault_name": vault.name,
                        "vault_id": vault.id,
                        "credential_count": vault.items,
                    },
                )
                if self.op_vault == vault.id:
                    vault_found = True
            if len(creds_vaults) == 1:
                self.op_vault = creds_vaults[0].id  # type: ignore
                vault_found = True
            if not vault_found:
                raise Exception(
                    f"No vault matching ID {self.op_vault} found on 1Password connect server {self.op_connect_host}. See https://github.com/1Password/connect-sdk-python/"
                )
        if self.service_client:
            from onepassword.types import VaultOverview

            vault_found = False
            vaults: list[VaultOverview] = asyncio.run(self.service_client.vaults.list())
            for vault in vaults:
                log.debug(
                    "Credential vault on 1Password service",
                    extra={"vault_title": vault.title, "vault_id": vault.id},
                )
                if self.op_vault == vault.id:
                    vault_found = True
            if len(vaults) == 1:
                self.op_vault = vaults[0].id
                vault_found = True
            if not vault_found:
                raise Exception(
                    f"No vault matching ID {self.op_vault} found in 1Password service. See https://github.com/1Password/onepassword-sdk-python/"
                )
        if not self.connect_client and not self.service_client:
            message = f"No 1Password client created. Either set environment variables ({OP_CONNECT_TOKEN_VAR} and {OP_CONNECT_HOST_VAR}, or {OP_SERVICE_ACCOUNT_TOKEN_VAR}) or define container secrets in {CONTAINER_SECRETS_PATH}."
            if assertion_check:
                raise AssertionError(message)
            else:
                log.debug(
                    "No 1Password client created",
                    extra={
                        "env_vars": [
                            OP_CONNECT_TOKEN_VAR,
                            OP_CONNECT_HOST_VAR,
                            OP_SERVICE_ACCOUNT_TOKEN_VAR,
                        ],
                        "container_secrets_path": CONTAINER_SECRETS_PATH,
                    },
                )

    def get_creds(self, creds_path) -> str:
        if self.connect_client:
            from onepasswordconnectsdk.errors import FailedToRetrieveItemException
            from onepasswordconnectsdk.models import Field, Item, Section, SummaryItem

            try:
                creds_path_parts = creds_path.split("/")
                item: Item = self.connect_client.get_item(
                    creds_path_parts[0],
                    self.op_vault,  # type: ignore
                )
                if len(creds_path_parts) == 1:
                    item_fields: list[Field] = item.fields  # type: ignore
                    if len(item_fields) == 1:
                        return item_fields[0].value  # type: ignore
                    else:
                        field_titles = []
                        for item_field in item_fields:
                            field_titles.append(item_field.label)
                        raise AssertionError(
                            f"Ambiguous field specification in {creds_path}. Available: {field_titles!s}"
                        )
                elif len(creds_path_parts) == 2:
                    field_labels = {}
                    item_fields: list[Field] = item.fields  # type: ignore
                    for item_field in item_fields:
                        if item_field.label not in field_labels:
                            field_labels[item_field.label] = 1
                        else:
                            field_labels[item_field.label] += 1
                        if item_field.label == creds_path_parts[1]:
                            return item_field.value  # type: ignore
                    raise AssertionError(
                        f"Ambiguous field specification in {creds_path}. Available: {field_labels!s}"
                    )
                elif len(creds_path_parts) == 3:
                    item_sections: list[Section] = item.sections  # type: ignore
                    section_id = None
                    for item_section in item_sections:
                        if item_section.label == creds_path_parts[1]:
                            section_id = item_section.id
                            break
                    if section_id is None:
                        raise AssertionError(
                            f"Section {creds_path_parts[1]} not found in item {creds_path} in vault {self.op_vault} on 1Password connect server {self.op_connect_host}."
                        )
                    item_fields: list[Field] = item.fields  # type: ignore
                    field_labels = {}
                    for item_field in item_fields:
                        if item_field.label not in field_labels:
                            field_labels[item_field.label] = 1
                        else:
                            field_labels[item_field.label] += 1
                        if item_field.section is None:
                            continue
                        if (
                            item_field.section.id == section_id
                            and item_field.label == creds_path_parts[2]
                        ):
                            return item_field.value  # type: ignore
                    raise AssertionError(
                        f"Ambiguous field specification in {creds_path}. Available: {field_labels!s}"
                    )
            except FailedToRetrieveItemException as e:
                items_summary: list[SummaryItem] = self.connect_client.get_items(
                    self.op_vault  # type: ignore
                )
                item_titles = []
                for item_summary in items_summary:
                    item_titles.append(item_summary.title)
                raise AssertionError(
                    f"Failed to retrieve item {creds_path} from vault {self.op_vault} on 1Password connect server {self.op_connect_host}: {e!s} (available: {item_titles!s})"
                ) from e
        elif self.service_client:
            return asyncio.run(
                self.service_client.secrets.resolve(f"op://{self.op_vault}/{creds_path}")
            )
        else:
            raise AssertionError(f"No credential client available for {creds_path}.")
        raise AssertionError(f"No credential retrieved for {creds_path}")

    def get_fields_from_sections(self, item_title, section_names: list[str]) -> dict[str, str]:
        key_value_pairs = {}
        if self.connect_client:
            from onepasswordconnectsdk.models import Field, Item, Section

            item: Item = self.connect_client.get_item(item_title, self.op_vault)  # type: ignore
            item_sections: list[Section] = item.sections  # type: ignore
            if item_sections is None:
                raise AssertionError(
                    f"No sections found in item {item_title} in vault {self.op_vault} on 1Password connect server {self.op_connect_host}."
                )
            section_ids = []
            for item_section in item_sections:
                if item_section.label in section_names:  # type: ignore
                    section_ids.append(item_section.id)
            item_fields: list[Field] = item.fields  # type: ignore
            for item_field in item_fields:  # type: ignore
                if item_field.section is None:  # type: ignore
                    continue
                if item_field.section.id in section_ids:  # type: ignore
                    key_value_pairs[item_field.label] = item_field.value  # type: ignore
            return key_value_pairs
        elif self.service_client:
            from onepassword.types import Item, ItemField, ItemOverview, ItemSection

            creds_items: list[ItemOverview] = asyncio.run(
                self.service_client.items.list(self.op_vault)  # type: ignore
            )
            for cred_item in creds_items:
                item: Item = asyncio.run(  # type: ignore[no-redef]
                    self.service_client.items.get(self.op_vault, cred_item.id)  # type: ignore
                )
                if item.title != item_title:
                    continue
                op_sections = {}
                if len(item.sections) > 0:
                    item_sections: list[ItemSection] = item.sections  # type: ignore[no-redef]
                    for item_section in item_sections:
                        op_sections[item_section.id] = item_section.title
                item_field: ItemField = None  # type: ignore
                for item_field in item.fields:
                    if item_field.section_id is None:
                        continue
                    op_section_title = op_sections[item_field.section_id]
                    if op_section_title in section_names:
                        if item_field.title in key_value_pairs:
                            raise AssertionError(
                                f"{item_field.title} already present, check duplicates across sections in {item.title}."
                            )
                        key_value_pairs[item_field.title] = item_field.value
            return key_value_pairs
        else:
            raise AssertionError(f"No credential client available for {item_title}.")
