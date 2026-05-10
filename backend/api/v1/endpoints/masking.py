from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List
from db.database import get_db
from schemas.masking import MaskingRuleCreate, MaskingRuleUpdate, MaskingRuleResponse
from services.masking_service import MaskingService
from core.security import get_current_user
from models.user import User

router = APIRouter(prefix="/masking", tags=["数据脱敏"])


@router.get("", response_model=List[MaskingRuleResponse])
async def list_masking_rules(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """获取所有脱敏规则"""
    return await MaskingService.get_all_rules(db)


@router.post("", response_model=MaskingRuleResponse, status_code=status.HTTP_201_CREATED)
async def create_masking_rule(
    body: MaskingRuleCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """创建脱敏规则（仅管理员）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    rule = await MaskingService.create_rule(db, body, current_user.id)
    await db.commit()
    await db.refresh(rule)
    return rule


@router.put("/{rule_id}", response_model=MaskingRuleResponse)
async def update_masking_rule(
    rule_id: int,
    body: MaskingRuleUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """更新脱敏规则（仅管理员）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    rule = await MaskingService.update_rule(db, rule_id, body)
    if not rule:
        raise HTTPException(status_code=404, detail="规则不存在")
    await db.commit()
    return rule


@router.delete("/{rule_id}")
async def delete_masking_rule(
    rule_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """删除脱敏规则（仅管理员）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    ok = await MaskingService.delete_rule(db, rule_id)
    if not ok:
        raise HTTPException(status_code=404, detail="规则不存在")
    await db.commit()
    return {"message": "删除成功"}


@router.post("/preview")
async def preview_masking(
    body: dict,
    current_user: User = Depends(get_current_user),
):
    """预览脱敏效果（用于配置页测试）"""
    from services.masking_service import MASK_FUNCTIONS, mask_custom
    value = body.get("value", "")
    mask_type = body.get("mask_type", "PHONE")
    custom_pattern = body.get("custom_pattern")
    custom_replacement = body.get("custom_replacement", "***")

    if mask_type == "CUSTOM":
        result = mask_custom(value, custom_pattern or "", custom_replacement)
    else:
        func = MASK_FUNCTIONS.get(mask_type)
        result = func(value) if func else value

    return {"original": value, "masked": result}
