from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from app.auth_utils import (
    ADMIN_ACTOR,
    get_optional_actor,
    require_admin_key,
    require_admin_or_user,
)
from app.database import get_db
from app.models import Collection, CollectionItem, Exam, User
from app.schemas import (
    AdminCollectionItem,
    CollectionAddItemsRequest,
    CollectionCreateRequest,
    CollectionDetailResponse,
    CollectionSummary,
    CollectionUpdateRequest,
    ExamSummary,
    MessageResponse,
)

router = APIRouter(tags=["Collections"])


def _is_admin(actor) -> bool:
    return actor is ADMIN_ACTOR or getattr(actor, "is_admin", False)


def _can_view_exam(exam: Exam, actor) -> bool:
    if (exam.visibility or "public") != "private":
        return True
    if _is_admin(actor):
        return True
    return isinstance(actor, User) and exam.owner_id is not None and actor.id == exam.owner_id


def _can_view_collection(collection: Collection, actor) -> bool:
    if (collection.visibility or "public") != "private":
        return True
    if _is_admin(actor):
        return True
    return isinstance(actor, User) and collection.owner_id is not None and actor.id == collection.owner_id


def _ensure_collection_write_permission(collection: Collection, actor) -> None:
    if _is_admin(actor):
        return
    if not isinstance(actor, User):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Vui lòng đăng nhập để chỉnh sửa gói môn học.",
        )
    if collection.owner_id is None or collection.owner_id != actor.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền chỉnh sửa hoặc xóa gói môn học này.",
        )


def _resolve_ordered_exams(db: Session, exam_ids: list[int], actor) -> list[Exam]:
    unique_ids: list[int] = []
    seen: set[int] = set()
    for raw_id in exam_ids:
        eid = int(raw_id)
        if eid not in seen:
            seen.add(eid)
            unique_ids.append(eid)

    if not unique_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Gói môn học cần chứa ít nhất 1 bộ đề thi.",
        )

    exams = db.query(Exam).filter(Exam.id.in_(unique_ids)).all()
    exam_map = {e.id: e for e in exams}

    ordered: list[Exam] = []
    for eid in unique_ids:
        exam = exam_map.get(eid)
        if exam is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy bộ đề #{eid}.",
            )
        if not _can_view_exam(exam, actor):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Bạn không có quyền thêm bộ đề riêng tư #{eid} vào gói môn học.",
            )
        ordered.append(exam)
    return ordered


def _serialize_collection_summary(collection: Collection, actor) -> CollectionSummary:
    visible_exams = [
        item.exam
        for item in sorted(collection.items, key=lambda it: it.order_index)
        if item.exam is not None and _can_view_exam(item.exam, actor)
    ]
    total_q = sum(int(e.total_questions or 0) for e in visible_exams)
    owner_name = collection.owner.full_name if collection.owner is not None else None
    return CollectionSummary(
        id=collection.id,
        title=collection.title,
        description=collection.description,
        subject=collection.subject,
        owner_id=collection.owner_id,
        owner_name=owner_name,
        visibility=collection.visibility or "public",
        exam_count=len(visible_exams),
        total_questions=total_q,
        created_at=collection.created_at,
    )


def _serialize_collection_detail(collection: Collection, actor) -> CollectionDetailResponse:
    visible_exams = [
        item.exam
        for item in sorted(collection.items, key=lambda it: it.order_index)
        if item.exam is not None and _can_view_exam(item.exam, actor)
    ]
    total_q = sum(int(e.total_questions or 0) for e in visible_exams)
    owner_name = collection.owner.full_name if collection.owner is not None else None
    return CollectionDetailResponse(
        id=collection.id,
        title=collection.title,
        description=collection.description,
        subject=collection.subject,
        owner_id=collection.owner_id,
        owner_name=owner_name,
        visibility=collection.visibility or "public",
        exam_count=len(visible_exams),
        total_questions=total_q,
        created_at=collection.created_at,
        exams=[ExamSummary.model_validate(e) for e in visible_exams],
    )


@router.get("/api/collections", response_model=list[CollectionSummary])
def list_collections(
    mine: bool = Query(default=False),
    db: Session = Depends(get_db),
    actor=Depends(get_optional_actor),
):
    """List public collections (plus unlisted/private collections owned by the authenticated user)."""
    query = (
        db.query(Collection)
        .options(
            joinedload(Collection.owner),
            joinedload(Collection.items).joinedload(CollectionItem.exam),
        )
    )

    if mine:
        if not isinstance(actor, User):
            return []
        query = query.filter(Collection.owner_id == actor.id)
    elif _is_admin(actor):
        pass
    elif isinstance(actor, User):
        query = query.filter(
            or_(Collection.visibility == "public", Collection.owner_id == actor.id)
        )
    else:
        query = query.filter(Collection.visibility == "public")

    collections = query.order_by(Collection.created_at.desc(), Collection.id.desc()).all()
    return [_serialize_collection_summary(c, actor) for c in collections]


@router.post("/api/collections", response_model=CollectionDetailResponse, status_code=status.HTTP_201_CREATED)
def create_collection(
    payload: CollectionCreateRequest,
    db: Session = Depends(get_db),
    actor=Depends(get_optional_actor),
):
    """Create a new Subject Collection bundling multiple exams under 1 shareable link."""
    visibility = payload.visibility or "unlisted"
    if visibility == "private" and not isinstance(actor, User) and not _is_admin(actor):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Vui lòng đăng nhập để tạo gói môn học ở chế độ Riêng tư.",
        )

    ordered_exams = _resolve_ordered_exams(db, payload.exam_ids, actor)

    owner_id = actor.id if isinstance(actor, User) else None
    collection = Collection(
        title=payload.title.strip(),
        description=(payload.description or "").strip() or None,
        subject=(payload.subject or "").strip() or None,
        owner_id=owner_id,
        visibility=visibility,
    )
    db.add(collection)
    db.flush()

    for idx, exam in enumerate(ordered_exams):
        db.add(
            CollectionItem(
                collection_id=collection.id,
                exam_id=exam.id,
                order_index=idx + 1,
            )
        )

    db.commit()
    loaded = (
        db.query(Collection)
        .options(
            joinedload(Collection.owner),
            joinedload(Collection.items).joinedload(CollectionItem.exam),
        )
        .filter(Collection.id == collection.id)
        .first()
    )
    return _serialize_collection_detail(loaded, actor)


@router.get("/api/collections/{collection_id}", response_model=CollectionDetailResponse)
def get_collection_detail(
    collection_id: int,
    db: Session = Depends(get_db),
    actor=Depends(get_optional_actor),
):
    """Fetch a Collection and its ordered list of exams for /collection/:id."""
    collection = (
        db.query(Collection)
        .options(
            joinedload(Collection.owner),
            joinedload(Collection.items).joinedload(CollectionItem.exam),
        )
        .filter(Collection.id == collection_id)
        .first()
    )
    if collection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy gói môn học này.",
        )
    if not _can_view_collection(collection, actor):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Gói môn học này đang ở chế độ Riêng tư.",
        )
    return _serialize_collection_detail(collection, actor)


@router.put("/api/collections/{collection_id}", response_model=CollectionDetailResponse)
def update_collection(
    collection_id: int,
    payload: CollectionUpdateRequest,
    db: Session = Depends(get_db),
    actor=Depends(require_admin_or_user),
):
    """Update a Collection's metadata and/or ordered exam list (owner or Admin only)."""
    collection = (
        db.query(Collection)
        .options(
            joinedload(Collection.owner),
            joinedload(Collection.items).joinedload(CollectionItem.exam),
        )
        .filter(Collection.id == collection_id)
        .first()
    )
    if collection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy gói môn học này.",
        )

    _ensure_collection_write_permission(collection, actor)

    if payload.title is not None:
        collection.title = payload.title.strip()
    if payload.description is not None:
        collection.description = payload.description.strip() or None
    if payload.subject is not None:
        collection.subject = payload.subject.strip() or None
    if payload.visibility is not None:
        collection.visibility = payload.visibility

    if payload.exam_ids is not None:
        ordered_exams = _resolve_ordered_exams(db, payload.exam_ids, actor)
        collection.items.clear()
        db.flush()
        for idx, exam in enumerate(ordered_exams):
            collection.items.append(
                CollectionItem(
                    exam_id=exam.id,
                    order_index=idx + 1,
                )
            )

    db.commit()
    db.expire_all()
    refreshed = (
        db.query(Collection)
        .options(
            joinedload(Collection.owner),
            joinedload(Collection.items).joinedload(CollectionItem.exam),
        )
        .filter(Collection.id == collection_id)
        .first()
    )
    return _serialize_collection_detail(refreshed, actor)


@router.delete("/api/collections/{collection_id}", response_model=MessageResponse)
def delete_collection(
    collection_id: int,
    db: Session = Depends(get_db),
    actor=Depends(require_admin_or_user),
):
    """Delete a Collection folder without deleting the exams inside it (owner or Admin only)."""
    collection = db.query(Collection).filter(Collection.id == collection_id).first()
    if collection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy gói môn học này.",
        )
    _ensure_collection_write_permission(collection, actor)
    db.delete(collection)
    db.commit()
    return MessageResponse(message="Đã xóa gói môn học.")


@router.post(
    "/api/collections/{collection_id}/duplicate",
    response_model=CollectionDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def duplicate_collection(
    collection_id: int,
    db: Session = Depends(get_db),
    actor=Depends(require_admin_or_user),
):
    """Clone an accessible Collection into the current user's account so they can customize it."""
    source = (
        db.query(Collection)
        .options(
            joinedload(Collection.owner),
            joinedload(Collection.items).joinedload(CollectionItem.exam),
        )
        .filter(Collection.id == collection_id)
        .first()
    )
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy gói môn học cần nhân bản.",
        )
    if not _can_view_collection(source, actor):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền nhân bản gói môn học riêng tư này.",
        )

    visible_exams = [
        item.exam
        for item in sorted(source.items, key=lambda it: it.order_index)
        if item.exam is not None and _can_view_exam(item.exam, actor)
    ]

    owner_id = actor.id if isinstance(actor, User) else None
    base_title = source.title.strip()
    copy_title = base_title if base_title.endswith("(Bản sao)") else f"{base_title} (Bản sao)"
    if len(copy_title) > 255:
        copy_title = copy_title[:245].rstrip() + " (Bản sao)"

    cloned = Collection(
        title=copy_title,
        description=source.description,
        subject=source.subject,
        owner_id=owner_id,
        visibility="unlisted",
    )
    db.add(cloned)
    db.flush()

    for idx, exam in enumerate(visible_exams):
        db.add(
            CollectionItem(
                collection_id=cloned.id,
                exam_id=exam.id,
                order_index=idx + 1,
            )
        )

    db.commit()
    loaded = (
        db.query(Collection)
        .options(
            joinedload(Collection.owner),
            joinedload(Collection.items).joinedload(CollectionItem.exam),
        )
        .filter(Collection.id == cloned.id)
        .first()
    )
    return _serialize_collection_detail(loaded, actor)


@router.post("/api/collections/{collection_id}/items", response_model=CollectionDetailResponse)
def add_exams_to_collection(
    collection_id: int,
    payload: CollectionAddItemsRequest,
    db: Session = Depends(get_db),
    actor=Depends(require_admin_or_user),
):
    """Append one or more exams to the end of a Collection (owner or Admin only)."""
    collection = (
        db.query(Collection)
        .options(
            joinedload(Collection.owner),
            joinedload(Collection.items).joinedload(CollectionItem.exam),
        )
        .filter(Collection.id == collection_id)
        .first()
    )
    if collection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy gói môn học này.",
        )
    _ensure_collection_write_permission(collection, actor)

    exams_to_add = _resolve_ordered_exams(db, payload.exam_ids, actor)
    existing_ids = {item.exam_id for item in collection.items}
    next_order = max((item.order_index for item in collection.items), default=0) + 1

    for exam in exams_to_add:
        if exam.id in existing_ids:
            continue
        collection.items.append(
            CollectionItem(
                exam_id=exam.id,
                order_index=next_order,
            )
        )
        existing_ids.add(exam.id)
        next_order += 1

    db.commit()
    db.expire_all()
    refreshed = (
        db.query(Collection)
        .options(
            joinedload(Collection.owner),
            joinedload(Collection.items).joinedload(CollectionItem.exam),
        )
        .filter(Collection.id == collection_id)
        .first()
    )
    return _serialize_collection_detail(refreshed, actor)


@router.delete(
    "/api/collections/{collection_id}/items/{exam_id}",
    response_model=CollectionDetailResponse,
)
def remove_exam_from_collection(
    collection_id: int,
    exam_id: int,
    db: Session = Depends(get_db),
    actor=Depends(require_admin_or_user),
):
    """Remove a single exam link from a Collection without deleting the exam itself."""
    collection = (
        db.query(Collection)
        .options(
            joinedload(Collection.owner),
            joinedload(Collection.items).joinedload(CollectionItem.exam),
        )
        .filter(Collection.id == collection_id)
        .first()
    )
    if collection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy gói môn học này.",
        )
    _ensure_collection_write_permission(collection, actor)

    target_item = next((it for it in collection.items if it.exam_id == exam_id), None)
    if target_item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Bộ đề này không nằm trong gói môn học.",
        )

    collection.items.remove(target_item)
    db.flush()
    for idx, item in enumerate(sorted(collection.items, key=lambda it: it.order_index)):
        item.order_index = idx + 1

    db.commit()
    db.expire_all()
    refreshed = (
        db.query(Collection)
        .options(
            joinedload(Collection.owner),
            joinedload(Collection.items).joinedload(CollectionItem.exam),
        )
        .filter(Collection.id == collection_id)
        .first()
    )
    return _serialize_collection_detail(refreshed, actor)


@router.get("/api/admin/collections", response_model=list[AdminCollectionItem])
def admin_list_collections(
    db: Session = Depends(get_db),
    _admin=Depends(require_admin_key),
):
    """Admin-only list of all collections across all users and visibility levels."""
    collections = (
        db.query(Collection)
        .options(
            joinedload(Collection.owner),
            joinedload(Collection.items).joinedload(CollectionItem.exam),
        )
        .order_by(Collection.created_at.desc(), Collection.id.desc())
        .all()
    )
    result: list[AdminCollectionItem] = []
    for c in collections:
        exams = [it.exam for it in c.items if it.exam is not None]
        result.append(
            AdminCollectionItem(
                id=c.id,
                title=c.title,
                description=c.description,
                subject=c.subject,
                owner_id=c.owner_id,
                owner_name=c.owner.full_name if c.owner is not None else None,
                owner_email=c.owner.email if c.owner is not None else None,
                visibility=c.visibility or "public",
                exam_count=len(exams),
                total_questions=sum(int(e.total_questions or 0) for e in exams),
                created_at=c.created_at,
            )
        )
    return result
