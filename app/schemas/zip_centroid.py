"""US zip-code centre points from the Census ZCTA Gazetteer (US-3.2 distance precision).

Reference data: downloaded by an operator refresh, then read locally, so a patient's or a site's
zip code never leaves the system when distances are computed.
"""

from pydantic import BaseModel, ConfigDict, Field

ZIP_CODE_PATTERN = r"^\d{5}$"
# Mirrors zip_centroids.zip_code (String(5)).
ZIP_CODE_LENGTH = 5
# ZCTA files from 2020 on share one column layout; earlier vintages use other boundaries.
FIRST_GAZETTEER_YEAR = 2020
LAST_GAZETTEER_YEAR = 2100


class ZipCentroidRecord(BaseModel):
    """Internal transfer record: one ZCTA's internal point, as the Census publishes it."""

    model_config = ConfigDict(frozen=True)

    zip_code: str = Field(pattern=ZIP_CODE_PATTERN)
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)


class ZipCentroidDataset(BaseModel):
    """Internal transfer record: one whole, validated Gazetteer file."""

    model_config = ConfigDict(frozen=True)

    year: int
    source_url: str
    records: list[ZipCentroidRecord] = Field(default_factory=list)

    @property
    def source_vintage(self) -> str:
        return f"{self.year} ZCTA Gazetteer"


class ZipCentroidChanges(BaseModel):
    model_config = ConfigDict(frozen=True)

    inserted: int
    updated: int
    removed: int


class ZipCentroidRefreshRequest(BaseModel):
    year: int | None = Field(
        default=None,
        ge=FIRST_GAZETTEER_YEAR,
        le=LAST_GAZETTEER_YEAR,
        description="Census Gazetteer year to load. Omit to load the latest published file.",
    )


class ZipCentroidRefreshResult(BaseModel):
    source_vintage: str
    source_url: str
    loaded: int = Field(description="Zip-code centres in the downloaded file.")
    inserted: int
    updated: int = Field(description="Zip codes whose centre moved since the last refresh.")
    removed: int = Field(
        description="Zip codes no longer published; their sites fall back to the city centre."
    )
    unchanged: bool = Field(description="True when the stored data already matched the file.")
