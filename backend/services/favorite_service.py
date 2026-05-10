from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, desc
from typing import Optional, List
from models.query_favorite import QueryFavorite
from schemas.query import QueryFavoriteCreate, QueryFavoriteUpdate


class FavoriteService:
    @staticmethod
    async def create_favorite(db: AsyncSession, data: QueryFavoriteCreate, user_id: int) -> QueryFavorite:
        fav = QueryFavorite(
            user_id=user_id,
            connection_id=data.connection_id,
            title=data.title,
            description=data.description,
            sql_text=data.sql_text,
            db_type=data.db_type,
            database_name=data.database_name,
            tags=data.tags,
            is_public=data.is_public,
        )
        db.add(fav)
        await db.flush()
        await db.refresh(fav)
        return fav

    @staticmethod
    async def get_favorites(db: AsyncSession, user_id: int, keyword: Optional[str] = None) -> List[QueryFavorite]:
        query = select(QueryFavorite).where(
            (QueryFavorite.user_id == user_id) | (QueryFavorite.is_public == True)
        )
        if keyword:
            query = query.where(
                QueryFavorite.title.contains(keyword) | QueryFavorite.sql_text.contains(keyword)
            )
        query = query.order_by(desc(QueryFavorite.created_at))
        result = await db.execute(query)
        return list(result.scalars().all())

    @staticmethod
    async def update_favorite(db: AsyncSession, fav_id: int, user_id: int, data: QueryFavoriteUpdate) -> Optional[QueryFavorite]:
        result = await db.execute(
            select(QueryFavorite).where(QueryFavorite.id == fav_id, QueryFavorite.user_id == user_id)
        )
        fav = result.scalar_one_or_none()
        if not fav:
            return None
        update_data = data.model_dump(exclude_none=True)
        for k, v in update_data.items():
            setattr(fav, k, v)
        await db.flush()
        await db.refresh(fav)
        return fav

    @staticmethod
    async def delete_favorite(db: AsyncSession, fav_id: int, user_id: int) -> bool:
        result = await db.execute(
            select(QueryFavorite).where(QueryFavorite.id == fav_id, QueryFavorite.user_id == user_id)
        )
        fav = result.scalar_one_or_none()
        if not fav:
            return False
        await db.delete(fav)
        return True
