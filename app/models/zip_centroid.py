from sqlalchemy import Double, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class ZipCentroid(Base):
    """A US zip code's centre point (Census ZCTA internal point), for site distance (US-3.2).

    Reference data, rebuilt by the operator refresh and never audited: it records no clinical
    decision. `source_vintage` names the Census file the coordinates came from; a newer file with
    identical coordinates leaves it as it was, since that file is still a true source.
    """

    __tablename__ = "zip_centroids"

    zip_code: Mapped[str] = mapped_column(String(5), primary_key=True)
    latitude: Mapped[float] = mapped_column(Double, nullable=False)
    longitude: Mapped[float] = mapped_column(Double, nullable=False)
    source_vintage: Mapped[str] = mapped_column(String(50), nullable=False)
