"""Automatic Economic Sector, Category, and Subcategory detection & deduplication."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Union

from database.integrated_db import IntegratedMatrixRepository
from database.international_db import InternationalDatabaseManager, infer_economic_sector

logger = logging.getLogger("business_matrix.category_manager")


@dataclass
class TaxonomyResolution:
    """Result of resolving/creating a sector-category-subcategory hierarchy."""

    sector_id: int
    category_id: int
    subcategory_id: int
    economic_sector: str
    category: str
    subcategory: str
    created_sector: bool
    created_category: bool
    created_subcategory: bool


class CategoryManager:
    """Detects, deduplicates, and associates Economic Sectors, Categories, and Subcategories."""

    def __init__(self, db_manager: Union[InternationalDatabaseManager, IntegratedMatrixRepository]) -> None:
        self.db_manager = db_manager

    def resolve_and_register(
        self,
        economic_sector: str,
        category: str,
        subcategory: str,
        category_description: str = "",
        subcategory_description: str = "",
        scope: str = "international",
    ) -> TaxonomyResolution:
        inferred_sector = infer_economic_sector(category, economic_sector)
        if isinstance(self.db_manager, IntegratedMatrixRepository):
            res = self.db_manager.resolve_or_create_taxonomy(
                economic_sector=inferred_sector,
                category=category,
                subcategory=subcategory,
                category_description=category_description,
                subcategory_description=subcategory_description,
                scope=scope,
            )
        else:
            res = self.db_manager.resolve_or_create_taxonomy(
                economic_sector=inferred_sector,
                category=category,
                subcategory=subcategory,
                scope=scope,
            )
        if res["created_category"] or res["created_subcategory"]:
            logger.info(
                "Taxonomy updated: Sector='%s' (new=%s), Category='%s' (new=%s), Subcategory='%s' (new=%s)",
                res["economic_sector"],
                res["created_sector"],
                res["category"],
                res["created_category"],
                res["subcategory"],
                res["created_subcategory"],
            )
        return TaxonomyResolution(**res)

    def get_known_categories(self) -> List[str]:
        if isinstance(self.db_manager, IntegratedMatrixRepository):
            rows = self.db_manager.query_categories_detailed()
        else:
            rows = self.db_manager.query_categories_summary()
        return [r["category"] for r in rows]

    def get_taxonomy_snapshot(self) -> Dict[str, Any]:
        if isinstance(self.db_manager, IntegratedMatrixRepository):
            return {
                "sectors": self.db_manager.query_sectors_detailed(),
                "categories": self.db_manager.query_categories_detailed(),
                "subcategories": self.db_manager.query_subcategories_detailed(),
            }
        return {
            "sectors": self.db_manager.query_sectors_summary(),
            "categories": self.db_manager.query_categories_summary(),
            "subcategories": self.db_manager.query_subcategories_summary(),
        }
