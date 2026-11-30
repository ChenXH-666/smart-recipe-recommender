# -*- coding: utf-8 -*-
"""接口层单元测试（补充）—— 覆盖用户中心 / 点评 / 心得 / 套餐核心流程。

复用 conftest.client（get_db 注入 SQLite + Chroma stub），
并通过共享的 db 会话直接播种测试数据，聚焦各模块的主干业务与权限。
"""
from datetime import datetime, timedelta

import pytest

from app.models import (
    Recipe, Ingredient, RecipeIngredient, MealPlan, UserFavorite, UserBrowseHistory,
    CookingNote,
)


def _register(client, username="chef", email="chef@a.com", password="pass1234"):
    r = client.post("/api/auth/register", json={
        "username": username, "email": email, "password": password,
    })
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _login(client, username="chef", password="pass1234"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _approved_recipe(db, author_id, title="红烧肉", cost=20):
    r = Recipe(title=title, description=title, status="approved",
               is_deleted=0, author_id=author_id, estimated_cost=cost)
    db.add(r)
    db.commit()
    return r.id


def _approved_recipe_with_ingredient(db, author_id, title="有食材菜", cost=15):
    ing = Ingredient(name="猪肉", diet_tags=["meat"])
    db.add(ing)
    db.flush()
    r = Recipe(title=title, status="approved", is_deleted=0,
               author_id=author_id, estimated_cost=cost)
    db.add(r)
    db.flush()
    db.add(RecipeIngredient(recipe_id=r.id, ingredient_id=ing.id,
                            quantity="200克", sort_order=0))
    db.commit()
    return r.id


# ------------------------------- 用户中心 -------------------------------

class TestUsers:
    def test_preferences_roundtrip(self, client, db):
        _register(client)
        token = _login(client)
        put = client.put("/api/users/preferences", json={
            "cuisines": ["粤菜"], "diet_tags": ["seafood"], "free_text": "不吃辣",
        }, headers=_auth(token))
        assert put.status_code == 200
        got = client.get("/api/users/preferences", headers=_auth(token))
        assert got.json()["diet_tags"] == ["seafood"]
        assert got.json()["cuisines"] == ["粤菜"]

    def test_update_profile(self, client, db):
        _register(client)
        token = _login(client)
        r = client.put("/api/users/profile", json={"nickname": "暖心大厨"},
                       headers=_auth(token))
        assert r.status_code == 200
        assert r.json()["nickname"] == "暖心大厨"

    def test_change_password_rejects_weak_composition(self, client):
        _register(client)
        token = _login(client)
        r = client.put("/api/users/password", json={
            "old_password": "pass1234", "new_password": "12345678",
        }, headers=_auth(token))
        assert r.status_code == 400
        assert "字母" in r.json()["message"]

    def test_favorites_lifecycle(self, client, db):
        uid = _register(client)
        token = _login(client)
        rid = _approved_recipe(db, uid)
        add = client.post("/api/users/favorites",
                          params={"favorite_type": "recipe", "favorite_id": rid},
                          headers=_auth(token))
        assert add.status_code == 200
        fav_id = add.json()["id"]
        lst = client.get("/api/users/favorites", headers=_auth(token))
        assert lst.json()["total"] == 1
        rmv = client.delete(f"/api/users/favorites/{fav_id}", headers=_auth(token))
        assert rmv.status_code == 200

    def test_browse_history_record_and_list(self, client, db):
        uid = _register(client)
        token = _login(client)
        rid = _approved_recipe(db, uid)
        rec = client.post("/api/users/history", params={"recipe_id": rid},
                          headers=_auth(token))
        assert rec.status_code == 200
        hist = client.get("/api/users/history", headers=_auth(token))
        assert hist.json()["total"] == 1

    def test_browse_history_unique_constraint_guards_duplicates(self, db):
        """并发兜底：唯一约束 (user_id, recipe_id) 拦截直接重复插入。

        模拟并发竞态的后果——绕过应用层 upsert 直接往表里插两条
        同 (user_id, recipe_id) 的记录，第二条必须被数据库拒绝；
        若无唯一约束，该场景会产生重复行（浏览历史列表重复+热度虚增）。
        """
        from app.models import UserBrowseHistory
        from sqlalchemy.exc import IntegrityError

        # 直接用 db session 造数（不走 client，绕开应用层去重）
        from app.models import User
        u = User(username="h1", email="h1@x.com", password_hash="x", role="user")
        db.add(u)
        db.flush()
        r = Recipe(title="历史菜", status="approved", is_deleted=0, author_id=u.id)
        db.add(r)
        db.flush()
        db.add(UserBrowseHistory(user_id=u.id, recipe_id=r.id, viewed_at=datetime.now()))
        db.flush()
        db.add(UserBrowseHistory(user_id=u.id, recipe_id=r.id, viewed_at=datetime.now()))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    def test_add_favorite_race_returns_400_not_500(self, client, db):
        """并发兜底：重复收藏直接撞唯一约束时返回 400 而非 500。

        应用层先查后插在并发下会双双通过查重，第二个落库由
        uk_user_fav 唯一约束拦截；接口应把它转成语义一致的 400。
        """
        from app.models import UserFavorite

        uid = _register(client)
        token = _login(client)
        rid = _approved_recipe(db, uid)

        # 绕过接口先插一条（模拟另一并发请求抢先落库）
        db.add(UserFavorite(user_id=uid, favorite_type="recipe", favorite_id=rid))
        db.commit()

        # 此接口内 SELECT 查不到（commit 后 session 过期会重新查询，
        # 实际能查到则走 400 已收藏；查不到则 flush 撞约束走 IntegrityError
        # 分支——两条路径都应返回 400，绝不允许 500）
        r = client.post("/api/users/favorites",
                        params={"favorite_type": "recipe", "favorite_id": rid},
                        headers=_auth(token))
        assert r.status_code == 400
        assert "已收藏" in r.json()["message"]


# ------------------------------- 收藏 / 历史公开可见性回归 -------------------------------

@pytest.fixture()
def visibility_users(client):
    author_id = _register(client, "author", "author@a.com")
    reader_id = _register(client, "reader", "reader@a.com")
    return {
        "author_id": author_id,
        "reader_id": reader_id,
        "author_headers": _auth(_login(client, "author")),
        "reader_headers": _auth(_login(client, "reader")),
    }


@pytest.fixture()
def public_target_factory(db, visibility_users):
    def create(target_type, title):
        fields = dict(title=title, status="approved", is_deleted=0,
                      cover_image_url=f"/static/{title}.jpg")
        if target_type == "recipe":
            target = Recipe(author_id=visibility_users["author_id"], **fields)
        else:
            target = MealPlan(user_id=visibility_users["author_id"], is_public=1, **fields)
        db.add(target)
        db.commit()
        return target
    return create


_HIDDEN_TARGETS = [
    pytest.param("recipe", "status", "draft", id="recipe-draft"),
    pytest.param("recipe", "status", "pending", id="recipe-pending"),
    pytest.param("recipe", "status", "rejected", id="recipe-rejected"),
    pytest.param("recipe", "is_deleted", 1, id="recipe-deleted"),
    pytest.param("meal_plan", "is_public", 0, id="plan-private"),
    pytest.param("meal_plan", "status", "draft", id="plan-draft"),
    pytest.param("meal_plan", "status", "pending", id="plan-pending"),
    pytest.param("meal_plan", "status", "rejected", id="plan-rejected"),
    pytest.param("meal_plan", "is_deleted", 1, id="plan-deleted"),
]


class TestUserContentVisibility:
    @pytest.mark.parametrize("target_type,field,value", _HIDDEN_TARGETS)
    def test_hidden_detail_cannot_be_favorited_or_manually_recorded(
        self, client, db, visibility_users, public_target_factory, target_type, field, value,
    ):
        """回归：他人私有套餐详情为 404，不能通过收藏/历史猜 ID 绕过。"""
        target = public_target_factory(target_type, "hidden-target")
        setattr(target, field, value)
        db.commit()
        headers = visibility_users["reader_headers"]
        detail_path = "recipes" if target_type == "recipe" else "meal-plans"
        detail = client.get(f"/api/{detail_path}/{target.id}", headers=headers)
        assert detail.status_code == 404

        for path, params, missing_params in (
            ("favorites", {"favorite_type": target_type, "favorite_id": target.id},
             {"favorite_type": target_type, "favorite_id": 999999}),
            ("history", {f"{target_type}_id": target.id}, {f"{target_type}_id": 999999}),
        ):
            response = client.post(f"/api/users/{path}", params=params, headers=headers)
            missing = client.post(f"/api/users/{path}", params=missing_params, headers=headers)
            assert response.status_code == missing.status_code == 400
            assert response.json() == missing.json()

        assert db.query(UserFavorite).count() == 0
        assert db.query(UserBrowseHistory).count() == 0
        db.refresh(target)
        assert target.favorite_count == 0

    @pytest.mark.parametrize("remove_by", ["record", "item"])
    @pytest.mark.parametrize("target_type,field,value", _HIDDEN_TARGETS)
    def test_visibility_change_filters_before_pagination_and_allows_unfavorite(
        self, client, db, visibility_users, public_target_factory,
        target_type, field, value, remove_by,
    ):
        """公开内容收藏后转私有/下架/删除：隐藏标题封面，计数与分页一致，仍可取消。"""
        hidden = public_target_factory(target_type, "hidden-after-favorite")
        visible = public_target_factory(target_type, "still-public")
        other_type = "meal_plan" if target_type == "recipe" else "recipe"
        other = public_target_factory(other_type, "public-other-type")
        headers = visibility_users["reader_headers"]
        fav_ids = {}
        # 明确排序：待隐藏项最新，避免只在分页后丢弃导致首屏为空。
        for index, (kind, target) in enumerate(
            [(other_type, other), (target_type, visible), (target_type, hidden)]
        ):
            add = client.post("/api/users/favorites", params={
                "favorite_type": kind, "favorite_id": target.id,
            }, headers=headers)
            assert add.status_code == 200, add.text
            fav_ids[(kind, target.id)] = add.json()["id"]
            record = client.post("/api/users/history", params={f"{kind}_id": target.id},
                                 headers=headers)
            assert record.status_code == 200, record.text
            timestamp = datetime(2024, 1, 1) + timedelta(days=index)
            db.get(UserFavorite, add.json()["id"]).created_at = timestamp
            history = db.query(UserBrowseHistory).filter(
                UserBrowseHistory.user_id == visibility_users["reader_id"],
                getattr(UserBrowseHistory, f"{kind}_id") == target.id,
            ).one()
            history.viewed_at = timestamp
            db.commit()

        before = client.get("/api/users/favorites", params={"favorite_type": target_type},
                            headers=headers)
        assert before.status_code == 200
        assert before.json()["total"] == 2
        assert [item["data"]["id"] for item in before.json()["items"]] == [hidden.id, visible.id]
        assert client.get("/api/users/history", headers=headers).json()["total"] == 3

        setattr(hidden, field, value)
        db.commit()
        favorites = client.get("/api/users/favorites", params={
            "favorite_type": target_type, "page_size": 1,
        }, headers=headers)
        assert favorites.status_code == 200
        assert favorites.json()["total"] == 1
        assert [item["data"]["id"] for item in favorites.json()["items"]] == [visible.id]
        assert hidden.title not in favorites.text
        assert hidden.cover_image_url not in favorites.text
        second = client.get("/api/users/favorites", params={
            "favorite_type": target_type, "page_size": 1, "page": 2,
        }, headers=headers)
        assert second.json()["total"] == 1
        assert second.json()["items"] == []

        for page, expected in enumerate([(target_type, visible.id), (other_type, other.id)], 1):
            history = client.get("/api/users/history", params={"page_size": 1, "page": page},
                                 headers=headers)
            assert history.status_code == 200
            assert history.json()["total"] == 2
            assert [(item["type"], item["data"]["id"]) for item in history.json()["items"]] == [expected]
            assert hidden.title not in history.text
            assert hidden.cover_image_url not in history.text
        assert client.get("/api/users/history", params={"page_size": 1, "page": 3},
                          headers=headers).json()["items"] == []
        # 列表只过滤，不删除旧记录；另一用户也不能读到这些记录。
        assert db.query(UserFavorite).count() == 3
        assert db.query(UserBrowseHistory).count() == 3
        for path in ("favorites", "history"):
            assert client.get(f"/api/users/{path}", headers=visibility_users["author_headers"]).json()["total"] == 0

        fav_id = fav_ids[(target_type, hidden.id)]
        path = (f"/api/users/favorites/{fav_id}" if remove_by == "record"
                else f"/api/users/favorites/by/{target_type}/{hidden.id}")
        removed = client.delete(path, headers=headers)
        assert removed.status_code == 200
        db.expire_all()
        assert db.get(UserFavorite, fav_id) is None
        assert hidden.favorite_count == 0
        assert visible.favorite_count == 1

    @pytest.mark.parametrize("role", ["author", "admin"])
    def test_detail_privilege_does_not_allow_hidden_favorites_or_manual_history(
        self, client, db, visibility_users, public_target_factory, role,
    ):
        """作者/管理员详情权限保留，但用户中心仍采用公开可见口径。"""
        if role == "admin":
            token, _ = _register_admin(client, db)
            headers = _auth(token)
        else:
            headers = visibility_users["author_headers"]
        for target_type, detail_path, field, value in (
            ("recipe", "recipes", "status", "pending"),
            ("meal_plan", "meal-plans", "is_public", 0),
        ):
            target = public_target_factory(target_type, f"privileged-{target_type}")
            setattr(target, field, value)
            db.commit()
            assert client.get(f"/api/{detail_path}/{target.id}", headers=headers).status_code == 200
            assert client.post("/api/users/favorites", params={
                "favorite_type": target_type, "favorite_id": target.id,
            }, headers=headers).status_code == 400
            assert client.post("/api/users/history", params={f"{target_type}_id": target.id},
                               headers=headers).status_code == 400
        # 详情自动记录的非公开内容，也不能从历史列表回显。
        history = client.get("/api/users/history", headers=headers)
        assert history.json()["total"] == 0
        assert history.json()["items"] == []

    @pytest.mark.parametrize("target_type", ["recipe", "meal_plan"])
    def test_orphan_favorites_do_not_inflate_total(self, client, db, visibility_users, target_type):
        """多态收藏没有目标外键：遗留孤儿记录不计入可见 total，仍可取消。"""
        favorite = UserFavorite(user_id=visibility_users["reader_id"],
                                favorite_type=target_type, favorite_id=999999)
        db.add(favorite)
        db.commit()
        headers = visibility_users["reader_headers"]
        response = client.get("/api/users/favorites", params={"favorite_type": target_type},
                              headers=headers)
        assert response.status_code == 200
        assert response.json()["total"] == 0
        assert response.json()["items"] == []
        assert client.delete(f"/api/users/favorites/{favorite.id}", headers=headers).status_code == 200


# ------------------------------- 点评 -------------------------------

class TestReviews:
    def test_create_list_duplicate_and_delete(self, client, db):
        uid = _register(client)
        token = _login(client)
        rid = _approved_recipe(db, uid)

        create = client.post(f"/api/reviews/recipes/{rid}",
                             json={"rating": 5, "content": "不错"},
                             headers=_auth(token))
        assert create.status_code == 200
        review_id = create.json()["id"]

        lst = client.get(f"/api/reviews/recipes/{rid}")
        assert lst.json()["total"] == 1

        dup = client.post(f"/api/reviews/recipes/{rid}",
                          json={"rating": 4}, headers=_auth(token))
        assert dup.status_code == 400  # 不能重复点评

        assert client.delete(f"/api/reviews/{review_id}",
                             headers=_auth(token)).status_code == 200

        # 软删除后允许重新点评：复用原行恢复可见，唯一约束不应阻止重建
        again = client.post(f"/api/reviews/recipes/{rid}",
                            json={"rating": 3, "content": "改主意了"},
                            headers=_auth(token))
        assert again.status_code == 200
        assert again.json()["id"] == review_id
        assert again.json()["content"] == "改主意了"
        assert client.get(f"/api/reviews/recipes/{rid}").json()["total"] == 1


# ------------------------------- 烹饪心得 -------------------------------

class TestCookingNotes:
    def test_create_update_list_comment_delete(self, client, db):
        uid = _register(client)
        token = _login(client)
        rid = _approved_recipe(db, uid)

        create = client.post("/api/cooking-notes", json={
            "title": "今日家常", "content": "做法简单", "related_recipe_id": rid,
            "is_public": True,
        }, headers=_auth(token))
        assert create.status_code == 201
        note_id = create.json()["id"]

        assert client.get("/api/cooking-notes").json()["total"] == 1

        upd = client.put(f"/api/cooking-notes/{note_id}", json={"title": "改标题"},
                         headers=_auth(token))
        assert upd.status_code == 200
        assert upd.json()["title"] == "改标题"

        com = client.post(f"/api/cooking-notes/{note_id}/comments",
                          json={"content": "真不错"}, headers=_auth(token))
        assert com.status_code == 201

        rmv = client.delete(f"/api/cooking-notes/{note_id}", headers=_auth(token))
        assert rmv.status_code == 200

    def test_related_recipe_must_be_approved_and_title_hidden(self, client, db):
        uid = _register(client)
        token = _login(client)
        rid = _approved_recipe(db, uid)

        create = client.post("/api/cooking-notes", json={
            "title": "关联公开菜谱", "content": "好吃", "related_recipe_id": rid,
        }, headers=_auth(token))
        assert create.status_code == 201
        note_id = create.json()["id"]

        # 菜谱后续被驳回/下架：公开心得不再回显标题
        db.query(Recipe).filter(Recipe.id == rid).update({"status": "pending"})
        db.commit()
        got = client.get(f"/api/cooking-notes/{note_id}")
        assert got.status_code == 200
        assert got.json()["related_recipe_title"] is None

        # 新心得也不能关联未过审菜谱
        pending = Recipe(title="未过审菜", status="pending", is_deleted=0, author_id=uid)
        db.add(pending)
        db.commit()
        rejected = client.post("/api/cooking-notes", json={
            "title": "非法关联", "content": "不应成功", "related_recipe_id": pending.id,
        }, headers=_auth(token))
        assert rejected.status_code == 400
        assert "未通过审核" in rejected.json()["message"]


# ------------------------------- 套餐 -------------------------------

class TestMealPlans:
    def test_create_pending_shopping_list_and_delete(self, client, db):
        uid = _register(client)
        token = _login(client)
        rid = _approved_recipe_with_ingredient(db, uid, title="肉末茄子")

        create = client.post("/api/meal-plans", json={
            "title": "周末套餐", "description": "两菜一汤", "is_public": True,
            "items": [{"recipe_id": rid, "sort_order": 0}],
        }, headers=_auth(token))
        assert create.status_code == 201
        plan_id = create.json()["id"]
        assert create.json()["status"] == "pending"  # 普通用户待审核

        # 普通用户创建的待审核套餐不应出现在公开广场
        assert client.get("/api/meal-plans").json()["total"] == 0
        # 我的套餐可见
        assert client.get("/api/meal-plans", params={"mine": 1},
                          headers=_auth(token)).json()["total"] == 1

        # 生成购物清单（作者可访问自己的待审核套餐）
        sl = client.get(f"/api/meal-plans/{plan_id}/shopping-list",
                        headers=_auth(token))
        assert sl.status_code == 200

        # 详情
        det = client.get(f"/api/meal-plans/{plan_id}", headers=_auth(token))
        assert det.status_code == 200

        assert client.delete(f"/api/meal-plans/{plan_id}",
                             headers=_auth(token)).status_code == 200

    def test_create_plan_requires_auth(self, client):
        assert client.post("/api/meal-plans",
                           json={"title": "匿名套餐", "items": []}).status_code == 401


# ------------------------------- 食材提交与审核 -------------------------------

def _register_admin(client, db, username="boss", email="boss@a.com"):
    """注册并提升为管理员，返回 (token, uid)"""
    from app.models import User
    uid = _register(client, username=username, email=email)
    db.query(User).filter(User.id == uid).update({"role": "admin"})
    db.commit()
    return _login(client, username=username), uid


class TestIngredientSubmitAndAudit:
    def test_user_submit_pending_then_admin_approve(self, client, db):
        _register(client)
        token = _login(client)

        # 普通用户提交食材 → pending
        r = client.post("/api/admin/ingredients",
                        params={"name": "羽衣甘蓝", "category": "蔬菜"},
                        headers=_auth(token))
        assert r.status_code == 200, r.text
        ing_id = r.json()["id"]

        # 未审核食材不出现在公开列表（创建菜谱下拉使用）
        pub = client.get("/api/admin/ingredients")
        assert pub.json()["total"] == 0

        # 普通用户不能按状态查看（管理员专属）
        assert client.get("/api/admin/ingredients",
                          params={"status": "pending"},
                          headers=_auth(token)).status_code == 403

        # 管理员看待审核列表，提交人昵称已回填
        admin_token, _ = _register_admin(client, db)
        pending = client.get("/api/admin/ingredients", params={"status": "pending"},
                              headers=_auth(admin_token))
        assert pending.json()["total"] == 1
        item = pending.json()["items"][0]
        assert item["id"] == ing_id
        assert item["status"] == "pending"
        assert item["submitter_name"] == "chef"

        # 审核通过 → 公开列表可见
        audit = client.post(f"/api/admin/ingredients/{ing_id}/audit",
                            json={"action": "approve"}, headers=_auth(admin_token))
        assert audit.status_code == 200
        pub = client.get("/api/admin/ingredients")
        assert pub.json()["total"] == 1
        assert pub.json()["items"][0]["name"] == "羽衣甘蓝"

    def test_admin_reject_ingredient_hidden_from_public(self, client, db):
        _register(client)
        token = _login(client)
        r = client.post("/api/admin/ingredients",
                        params={"name": "猫耳朵"},
                        headers=_auth(token))
        ing_id = r.json()["id"]

        admin_token, _ = _register_admin(client, db, username="boss2", email="boss2@a.com")
        audit = client.post(f"/api/admin/ingredients/{ing_id}/audit",
                            json={"action": "reject"}, headers=_auth(admin_token))
        assert audit.status_code == 200

        # 驳回食材不出现在公开列表，但管理员在已驳回视图可见
        assert client.get("/api/admin/ingredients").json()["total"] == 0
        rejected = client.get("/api/admin/ingredients", params={"status": "rejected"},
                              headers=_auth(admin_token))
        assert rejected.json()["total"] == 1

    def test_admin_create_directly_approved_and_duplicate_guard(self, client, db):
        admin_token, _ = _register_admin(client, db)
        r = client.post("/api/admin/ingredients",
                        params={"name": "admin蔬菜", "category": "蔬菜"},
                        headers=_auth(admin_token))
        assert r.status_code == 200

        # 管理员创建的食材直接 approved，公开列表立即可见
        pub = client.get("/api/admin/ingredients")
        assert pub.json()["total"] == 1
        assert pub.json()["items"][0]["status"] == "approved"

        # 重名拦截
        dup = client.post("/api/admin/ingredients",
                          params={"name": "admin蔬菜"},
                          headers=_auth(admin_token))
        assert dup.status_code == 400

    def test_submit_requires_login(self, client):
        assert client.post("/api/admin/ingredients",
                           params={"name": "匿名食材"}).status_code == 401


# ------------------------------- 安全机制 -------------------------------

class TestSecurity:
    """安全机制接口级验证：限流 429 / SQL 注入 / XSS 原样存储 / 越权。"""

    def test_login_rate_limit_returns_429_and_retry_after(self, client):
        """登录限流 10 次/60s：前 10 次正常处理，第 11 次触发 429 + Retry-After。"""
        _register(client)
        for _ in range(10):
            r = client.post("/api/auth/login", json={
                "username": "chef", "password": "wrong123"})
            assert r.status_code == 401
        limit = client.post("/api/auth/login", json={
            "username": "chef", "password": "pass1234"})
        assert limit.status_code == 429
        assert "Retry-After" in limit.headers
        assert "请求过于频繁" in limit.text

    def test_register_rate_limit_returns_429(self, client):
        """注册限流 5 次/60s：前 5 次成功，第 6 次触发 429。"""
        for i in range(5):
            r = client.post("/api/auth/register", json={
                "username": f"rl{i}", "email": f"rl{i}@a.com", "password": "pass1234"})
            assert r.status_code == 200, r.text
        limit = client.post("/api/auth/register", json={
            "username": "rl9", "email": "rl9@a.com", "password": "pass1234"})
        assert limit.status_code == 429

    def test_sqli_payload_returns_401_not_500(self, client):
        """SQL 注入载荷被 ORM 参数化查询当作普通用户名处理，绝不返回 500。"""
        _register(client)
        r = client.post("/api/auth/login", json={
            "username": "' OR '1'='1' --", "password": "' OR '1'='1"})
        assert r.status_code == 401

    def test_xss_review_content_stored_verbatim(self, client, db):
        """XSS 载荷在服务端原样存储不转义；（前端渲染时经 DOMPurify 清洗）。"""
        from app.models import RecipeReview
        uid = _register(client)
        token = _login(client)
        rid = _approved_recipe(db, uid)
        payload = {"rating": 4, "content": '<script>alert(1)</script>清淡好菜'}
        create = client.post(f"/api/reviews/recipes/{rid}", json=payload,
                             headers=_auth(token))
        assert create.status_code == 200
        row = db.query(RecipeReview).first()
        assert row.content == payload["content"]


# ------------------------------- 智能推荐接口防护 -------------------------------

class TestRecommendationQueryGuards:
    def test_query_length_and_budget_validation(self, client):
        too_long = client.post("/api/recommendations/query",
                               json={"query": "菜" * 201})
        assert too_long.status_code == 422

        negative_budget = client.post("/api/recommendations/query",
                                      json={"query": "番茄炒蛋", "budget": -1})
        assert negative_budget.status_code == 422

    def test_query_rate_limited_per_ip(self, client, monkeypatch):
        import app.api.recommendations as recommendations_api
        # 打桩检索服务，仅验证限流依赖本身
        monkeypatch.setattr(recommendations_api, "rag_recommend_by_query",
                            lambda *args, **kwargs: [])

        for _ in range(20):
            r = client.post("/api/recommendations/query", json={"query": "番茄炒蛋"})
            assert r.status_code == 200
        assert client.post("/api/recommendations/query",
                           json={"query": "番茄炒蛋"}).status_code == 429


# ------------------------------- 接口稳健性回归 -------------------------------

class TestFavoritesCheck:
    """GET /users/favorites/check：详情页单条收藏状态查询。"""

    def test_check_favorite_before_and_after(self, client, db):
        uid = _register(client)
        token = _login(client)
        rid = _approved_recipe(db, uid)

        before = client.get("/api/users/favorites/check",
                            params={"favorite_type": "recipe", "favorite_id": rid},
                            headers=_auth(token))
        assert before.status_code == 200
        assert before.json()["is_favorited"] is False

        client.post("/api/users/favorites",
                    params={"favorite_type": "recipe", "favorite_id": rid},
                    headers=_auth(token))
        after = client.get("/api/users/favorites/check",
                           params={"favorite_type": "recipe", "favorite_id": rid},
                           headers=_auth(token))
        assert after.json()["is_favorited"] is True

    def test_check_favorite_requires_login(self, client):
        r = client.get("/api/users/favorites/check",
                       params={"favorite_type": "recipe", "favorite_id": 1})
        assert r.status_code == 401


class TestTagFilterDedup:
    """tag_ids 多标签筛选：一个菜谱命中多个标签时不得重复计数/重复返回。"""

    def test_multi_tag_match_counts_once(self, client, db):
        from app.models import Tag, RecipeTag

        uid = _register(client)
        rid = _approved_recipe(db, uid, title="双标签菜")
        t1 = Tag(name="家常菜", type="cuisine")
        t2 = Tag(name="快手", type="scene")
        db.add_all([t1, t2])
        db.flush()
        db.add_all([RecipeTag(recipe_id=rid, tag_id=t1.id),
                    RecipeTag(recipe_id=rid, tag_id=t2.id)])
        db.commit()

        # 同一菜谱同时命中两个标签：JOIN 实现会返回 2 行、total=2
        r = client.get("/api/recipes", params={"tag_ids": f"{t1.id},{t2.id}"})
        assert r.status_code == 200
        assert r.json()["total"] == 1
        assert [it["id"] for it in r.json()["items"]] == [rid]


class TestConversationOrdering:
    """会话列表按最新活跃排序：rewind-edit 变更消息后 updated_at 必须刷新。"""

    def test_rewind_edit_bumps_updated_at(self, client, db):
        from app.models import AiConversation, AiMessage

        uid = _register(client)
        token = _login(client)
        past = datetime(2020, 1, 1, 0, 0, 0)
        conv = AiConversation(user_id=uid, title="旧会话",
                              created_at=past, updated_at=past)
        db.add(conv)
        db.flush()
        msg1 = AiMessage(conversation_id=conv.id, role="user", content="问题一")
        msg2 = AiMessage(conversation_id=conv.id, role="assistant", content="回答一")
        db.add_all([msg1, msg2])
        db.commit()

        r = client.post(f"/api/ai/conversations/{conv.id}/rewind-edit",
                        json={"message_id": msg1.id, "new_content": "改一下"},
                        headers=_auth(token))
        assert r.status_code == 200, r.text

        db.expire_all()
        refreshed = db.query(AiConversation).get(conv.id)
        assert refreshed.updated_at > past


class TestSystemCountersDoNotBumpUpdatedAt:
    """浏览/收藏/评论等系统指标只更新计数，不得刷新内容 updated_at。

    回归背景：详情页的 view_count 原子 UPDATE 会触发 SQLAlchemy onupdate
    与 MySQL ON UPDATE CURRENT_TIMESTAMP，导致用户每次查看菜谱，详情页
    "最后更新"都显示当前时间；收藏数、评论数同理。
    """

    OLD = datetime(2024, 1, 2, 9, 30, 0)

    def _seed_recipe(self, db, uid, title="计数菜"):
        recipe = Recipe(
            title=title, status="approved", is_deleted=0,
            author_id=uid, updated_at=self.OLD,
        )
        db.add(recipe)
        db.commit()
        return recipe.id

    def _seed_plan(self, db, uid, title="计数套餐"):
        plan = MealPlan(
            user_id=uid, title=title, status="approved",
            is_public=1, is_deleted=0, updated_at=self.OLD,
        )
        db.add(plan)
        db.commit()
        return plan.id

    def test_recipe_view_preserves_updated_at(self, client, db):
        uid = _register(client)
        rid = self._seed_recipe(db, uid)

        r = client.get(f"/api/recipes/{rid}")
        assert r.status_code == 200, r.text
        assert r.json()["updated_at"].startswith("2024-01-02T09:30:00")

        db.expire_all()
        row = db.get(Recipe, rid)
        assert row.view_count == 1
        assert row.updated_at == self.OLD

    def test_meal_plan_view_preserves_updated_at(self, client, db):
        uid = _register(client)
        pid = self._seed_plan(db, uid)

        r = client.get(f"/api/meal-plans/{pid}")
        assert r.status_code == 200, r.text

        db.expire_all()
        row = db.get(MealPlan, pid)
        assert row.view_count == 1
        assert row.updated_at == self.OLD

    @pytest.mark.parametrize("target_type", ["recipe", "meal_plan"])
    def test_favorite_toggle_preserves_updated_at(self, client, db, target_type):
        uid = _register(client)
        token = _login(client)
        if target_type == "recipe":
            target_id = self._seed_recipe(db, uid)
            model = Recipe
        else:
            target_id = self._seed_plan(db, uid)
            model = MealPlan

        add = client.post("/api/users/favorites", params={
            "favorite_type": target_type, "favorite_id": target_id,
        }, headers=_auth(token))
        assert add.status_code == 200, add.text
        db.expire_all()
        row = db.get(model, target_id)
        assert row.favorite_count == 1
        assert row.updated_at == self.OLD

        remove = client.delete(f"/api/users/favorites/{add.json()['id']}",
                               headers=_auth(token))
        assert remove.status_code == 200, remove.text
        db.expire_all()
        row = db.get(model, target_id)
        assert row.favorite_count == 0
        assert row.updated_at == self.OLD

    def test_cooking_note_view_and_comment_counts_preserve_updated_at(self, client, db):
        author_id = _register(client)
        _register(client, "reader", "reader@a.com")
        reader_token = _login(client, "reader")
        note = CookingNote(
            user_id=author_id, title="计数心得", content="正文",
            is_public=1, is_deleted=0, updated_at=self.OLD,
        )
        db.add(note)
        db.commit()
        nid = note.id

        view = client.get(f"/api/cooking-notes/{nid}")
        assert view.status_code == 200, view.text
        db.expire_all()
        row = db.get(CookingNote, nid)
        assert row.view_count == 1
        assert row.updated_at == self.OLD

        comment = client.post(f"/api/cooking-notes/{nid}/comments",
                              json={"content": "写得好"},
                              headers=_auth(reader_token))
        assert comment.status_code == 201, comment.text
        db.expire_all()
        row = db.get(CookingNote, nid)
        assert row.comment_count == 1
        assert row.updated_at == self.OLD

        remove = client.delete(f"/api/cooking-notes/comments/{comment.json()['id']}",
                               headers=_auth(reader_token))
        assert remove.status_code == 200, remove.text
        db.expire_all()
        row = db.get(CookingNote, nid)
        assert row.comment_count == 0
        assert row.updated_at == self.OLD

    def test_recipe_draft_save_preserves_updated_at(self, client, db):
        uid = _register(client)
        token = _login(client)
        rid = self._seed_recipe(db, uid)

        # 存草稿属于"编辑了但没有上传"，不应刷新"最后更新"
        r = client.put(f"/api/recipes/{rid}",
                       json={"title": "草稿改名", "status": "draft"},
                       headers=_auth(token))
        assert r.status_code == 200, r.text
        db.expire_all()
        row = db.get(Recipe, rid)
        assert row.title == "草稿改名"
        assert row.status == "draft"
        assert row.updated_at == self.OLD

    def test_recipe_submit_bumps_updated_at(self, client, db):
        uid = _register(client)
        token = _login(client)
        rid = self._seed_recipe(db, uid)

        # 提交审核属于"修改并上传"，应刷新"最后更新"
        r = client.put(f"/api/recipes/{rid}",
                       json={"title": "提交改名", "status": "pending"},
                       headers=_auth(token))
        assert r.status_code == 200, r.text
        db.expire_all()
        row = db.get(Recipe, rid)
        assert row.status == "pending"
        assert row.updated_at > self.OLD

    def test_meal_plan_draft_save_preserves_updated_at(self, client, db):
        uid = _register(client)
        token = _login(client)
        rid = self._seed_recipe(db, uid)
        pid = self._seed_plan(db, uid)

        r = client.put(f"/api/meal-plans/{pid}",
                       json={"title": "套餐草稿", "status": "draft",
                             "items": [{"recipe_id": rid, "sort_order": 0}]},
                       headers=_auth(token))
        assert r.status_code == 200, r.text
        db.expire_all()
        row = db.get(MealPlan, pid)
        assert row.status == "draft"
        assert row.updated_at == self.OLD

    def test_admin_audit_preserves_updated_at(self, client, db):
        author_id = _register(client)
        admin_token, _ = _register_admin(client, db)
        rid = self._seed_recipe(db, author_id)

        # 审核只改状态、不修改内容，不应刷新"最后更新"
        r = client.post(f"/api/admin/recipes/{rid}/audit",
                        json={"action": "approve"},
                        headers=_auth(admin_token))
        assert r.status_code == 200, r.text
        db.expire_all()
        row = db.get(Recipe, rid)
        assert row.status == "approved"
        assert row.updated_at == self.OLD
