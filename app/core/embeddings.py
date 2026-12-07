"""The vector space trial criteria and patient queries are embedded into (US-3.1).

Shared by the column type (`app/models/`) and the client that requests vectors (`app/clients/`),
which may not import each other's layers.
"""

# Fixed by the column type: changing it requires a migration and re-embedding every study.
CRITERIA_EMBEDDING_DIMENSIONS = 1536
