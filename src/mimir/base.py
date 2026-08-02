from pydantic import BaseModel, ConfigDict

SCHEMA_VERSION = "0.1.0"


class DocModelBase(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class VersionedModel(DocModelBase):
    schema_version: str = SCHEMA_VERSION
