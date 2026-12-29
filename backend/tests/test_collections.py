import sys
import unittest
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.auth_utils import ADMIN_ACTOR
from app.database import Base
from app.models import Exam, User
from app.routers.collections import (
    add_exams_to_collection,
    admin_list_collections,
    create_collection,
    delete_collection,
    duplicate_collection,
    get_collection_detail,
    list_collections,
    remove_exam_from_collection,
    update_collection,
)
from app.schemas import (
    CollectionAddItemsRequest,
    CollectionCreateRequest,
    CollectionUpdateRequest,
)


class TestCollectionsStudySets(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=self.engine)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)

    def tearDown(self):
        self.engine.dispose()

    def test_collection_crud_ordering_visibility_and_permissions(self):
        db = self.SessionLocal()
        try:
            owner = User(email="owner@example.com", full_name="Nguyen Van A", password_hash="h", is_verified=True)
            other = User(email="other@example.com", full_name="Tran Thi B", password_hash="h", is_verified=True)
            db.add_all([owner, other])
            db.flush()

            e1 = Exam(title="Chương 1", total_questions=15, visibility="public", owner_id=owner.id)
            e2 = Exam(title="Chương 2", total_questions=20, visibility="public", owner_id=owner.id)
            e3 = Exam(title="Đề cuối kỳ", total_questions=40, visibility="unlisted", owner_id=owner.id)
            e_priv = Exam(title="Đề riêng tư", total_questions=10, visibility="private", owner_id=owner.id)
            db.add_all([e1, e2, e3, e_priv])
            db.commit()

            # 1. Guest cannot create private collection
            with self.assertRaises(HTTPException) as ctx_guest_priv:
                create_collection(
                    CollectionCreateRequest(
                        title="Private Guest",
                        visibility="private",
                        exam_ids=[e1.id],
                    ),
                    db=db,
                    actor=None,
                )
            self.assertEqual(ctx_guest_priv.exception.status_code, 401)

            # 2. Other user cannot bundle owner's private exam
            with self.assertRaises(HTTPException) as ctx_leak:
                create_collection(
                    CollectionCreateRequest(
                        title="Leak Attempt",
                        visibility="public",
                        exam_ids=[e_priv.id],
                    ),
                    db=db,
                    actor=other,
                )
            self.assertEqual(ctx_leak.exception.status_code, 403)

            # 3. Owner creates an unlisted collection with specific chapter order: e2 -> e1 -> e3
            created = create_collection(
                CollectionCreateRequest(
                    title="Triết học Mác - Lênin (Full)",
                    description="Gom 3 học phần cho nhóm lớp",
                    subject="Triết học",
                    visibility="unlisted",
                    exam_ids=[e2.id, e1.id, e3.id, e2.id],  # duplicate e2 should be deduplicated
                ),
                db=db,
                actor=owner,
            )
            self.assertEqual(created.exam_count, 3)
            self.assertEqual(created.total_questions, 75)
            self.assertEqual([ex.id for ex in created.exams], [e2.id, e1.id, e3.id])
            self.assertEqual(created.owner_name, "Nguyen Van A")

            # 4. Unlisted collection is NOT in public list for guests, but IS directly accessible by link /collection/:id
            guest_list = list_collections(mine=False, db=db, actor=None)
            self.assertEqual(len(guest_list), 0)

            owner_list = list_collections(mine=False, db=db, actor=owner)
            self.assertEqual(len(owner_list), 1)

            direct_guest_detail = get_collection_detail(created.id, db=db, actor=None)
            self.assertEqual(direct_guest_detail.title, "Triết học Mác - Lênin (Full)")
            self.assertEqual([ex.id for ex in direct_guest_detail.exams], [e2.id, e1.id, e3.id])

            # 5. Other user cannot edit or delete owner's collection
            with self.assertRaises(HTTPException) as ctx_edit_403:
                update_collection(
                    created.id,
                    CollectionUpdateRequest(title="Hacked"),
                    db=db,
                    actor=other,
                )
            self.assertEqual(ctx_edit_403.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx_del_403:
                delete_collection(created.id, db=db, actor=other)
            self.assertEqual(ctx_del_403.exception.status_code, 403)

            # 6. Owner updates order & switches to private
            updated = update_collection(
                created.id,
                CollectionUpdateRequest(
                    title="Triết học (Đã sắp xếp)",
                    visibility="private",
                    exam_ids=[e1.id, e2.id],
                ),
                db=db,
                actor=owner,
            )
            self.assertEqual(updated.title, "Triết học (Đã sắp xếp)")
            self.assertEqual(updated.visibility, "private")
            self.assertEqual(updated.exam_count, 2)
            self.assertEqual(updated.total_questions, 35)
            self.assertEqual([ex.id for ex in updated.exams], [e1.id, e2.id])

            # Private collection blocked for guest/other, allowed for owner & admin
            with self.assertRaises(HTTPException) as ctx_priv_403:
                get_collection_detail(created.id, db=db, actor=None)
            self.assertEqual(ctx_priv_403.exception.status_code, 403)

            admin_detail = get_collection_detail(created.id, db=db, actor=ADMIN_ACTOR)
            self.assertEqual(admin_detail.id, created.id)

            # 7. Deleting collection preserves the underlying exams
            del_res = delete_collection(created.id, db=db, actor=owner)
            self.assertIn("xóa", del_res.message.lower())
            self.assertIsNotNone(db.query(Exam).filter(Exam.id == e1.id).first())
            self.assertIsNotNone(db.query(Exam).filter(Exam.id == e2.id).first())
        finally:
            db.close()

    def test_duplicate_add_remove_items_and_admin_list(self):
        db = self.SessionLocal()
        try:
            owner = User(email="a@example.com", full_name="Owner A", password_hash="h", is_verified=True)
            friend = User(email="b@example.com", full_name="Friend B", password_hash="h", is_verified=True)
            db.add_all([owner, friend])
            db.flush()

            e1 = Exam(title="Chương 1", total_questions=10, visibility="public", owner_id=owner.id)
            e2 = Exam(title="Chương 2", total_questions=15, visibility="public", owner_id=owner.id)
            e3 = Exam(title="Đề giữa kỳ", total_questions=25, visibility="public", owner_id=friend.id)
            db.add_all([e1, e2, e3])
            db.commit()

            col = create_collection(
                CollectionCreateRequest(
                    title="Kinh tế chính trị",
                    subject="KTCT",
                    visibility="public",
                    exam_ids=[e1.id],
                ),
                db=db,
                actor=owner,
            )

            # Append e2 and duplicate e1 (should skip e1, append e2)
            added = add_exams_to_collection(
                col.id,
                CollectionAddItemsRequest(exam_ids=[e1.id, e2.id]),
                db=db,
                actor=owner,
            )
            self.assertEqual([x.id for x in added.exams], [e1.id, e2.id])
            self.assertEqual(added.total_questions, 25)

            # Friend duplicates owner's public collection into their own account
            cloned = duplicate_collection(col.id, db=db, actor=friend)
            self.assertEqual(cloned.owner_id, friend.id)
            self.assertEqual(cloned.visibility, "unlisted")
            self.assertIn("(Bản sao)", cloned.title)
            self.assertEqual([x.id for x in cloned.exams], [e1.id, e2.id])

            # Friend can now customize their own copy: append e3 and remove e1
            cloned_plus = add_exams_to_collection(
                cloned.id,
                CollectionAddItemsRequest(exam_ids=[e3.id]),
                db=db,
                actor=friend,
            )
            self.assertEqual([x.id for x in cloned_plus.exams], [e1.id, e2.id, e3.id])

            cloned_after_rm = remove_exam_from_collection(cloned.id, e1.id, db=db, actor=friend)
            self.assertEqual([x.id for x in cloned_after_rm.exams], [e2.id, e3.id])
            self.assertIsNotNone(db.query(Exam).filter(Exam.id == e1.id).first())

            # Admin sees both public and unlisted collections with owner emails
            admin_rows = admin_list_collections(db=db, _admin=ADMIN_ACTOR)
            self.assertEqual(len(admin_rows), 2)
            emails = {r.owner_email for r in admin_rows}
            self.assertEqual(emails, {"a@example.com", "b@example.com"})
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
