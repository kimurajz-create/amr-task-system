import psycopg2
from datetime import datetime
from psycopg2.extras import execute_values


# =========================
#   DB Manager
# =========================
class TaskDBManager:

    def __init__(self, db_config):
        self.db_config = db_config
        self.conn = None

    def connect(self):
        try:
            self.conn = psycopg2.connect(**self.db_config)
            print("✅ DB connected")
            self.ensure_reset_request_table()
            return True
        except Exception as e:
            print("❌ DB connect error:", e)
            self.conn = None
            return False

    def close(self):
        if self.conn:
            self.conn.close()
            print("🔒 DB connection closed")

    def _execute_query(self, query, params=None, fetch=False, commit=False):
        """執行 SQL 查詢的內部方法"""
        if not self.conn:
            # 嘗試重新連線 (增強健壯性)
            if not self.connect():
                print("錯誤: 資料庫連線無效。")
                raise Exception("DB connect failed")
                # 如果是查詢（fetch=True）→ 回傳空列表 []
                # 如果是寫入（fetch=False）→ 回傳 None
                # return [] if fetch else None
            
        try:
            #核心: 這是真正執行 SQL 語法的地方，遊標(cursor)是資料庫中執行命令和獲取結果的介面。
            with self.conn.cursor() as cur:
                cur.execute(query, params)
                #資料庫寫入與儲存 (commit)
                if commit:
                    self.conn.commit()
                # 取得查詢結果
                if fetch:
                    # 取得欄位名稱作為字典的 Key
                    col_names = [desc[0] for desc in cur.description]
                    return [dict(zip(col_names, row)) for row in cur.fetchall()]
                return None
        except Exception as e:
            print(f"❌ SQL 操作失敗: {e}")
            try:
                self.conn.rollback() # 發生錯誤時回滾，取消任何尚未 commit 的變動(像是執行了一半的交易被撤銷)
            except:
                pass
             # ⭐ 關鍵：標記連線失效
            self.conn = None
            raise e
        
    # =========================
    # 新增任務
    # =========================
    def add_new_task(self, start_point, target_point, mission_content, room_id):

        query_seq = """
        SELECT COALESCE(MAX(sequence),0)
        FROM tasks
        WHERE status IN ('Pending','Executing')
        """

        result = self._execute_query(query_seq, fetch=True)

        next_seq = result[0]["coalesce"] + 1

        insert_query = """
        INSERT INTO tasks
        (sequence,start_point,target_point,mission_content,room_id)
        VALUES (%s,%s,%s,%s,%s)
        RETURNING id
        """

        params = (next_seq, start_point, target_point, mission_content, room_id)

        result = self._execute_query(insert_query, params, fetch=True, commit=True)

        return result[0]["id"] if result else None

    # =========================
    # 查詢某 room 最新任務
    # =========================
    def get_latest_task_for_room(self, room_id):

        query = """
        SELECT id,status,room_id,mq_id,start_point,target_point,mission_content
        FROM tasks
        WHERE room_id=%s
        ORDER BY mq_id DESC NULLS LAST,id DESC
        LIMIT 1
        """
        result = self._execute_query(query, (room_id,), fetch=True)
        return result[0] if result else None

    def get_active_task_queue(self):
        """讀取尚未結束的任務，依派車順序排列。只讀，不改狀態。"""
        query = """
        SELECT id, sequence, status, room_id, start_point, target_point, mission_content
        FROM tasks
        WHERE status IN ('Pending', 'Executing')
        ORDER BY sequence ASC, id ASC
        """
        return self._execute_query(query, fetch=True) or []

    # =========================
    #    刪除任務
    # =========================
    def delete_task(self, task_id: int):
        query = "DELETE FROM tasks WHERE id = %s;"
        params = (task_id,)
        self._execute_query(query, params, commit=True)
        print(f"✅ 任務 ID {task_id} 已刪除。")

    def get_task_status(self, task_id):
        rows = self._execute_query(
            "SELECT status FROM tasks WHERE id = %s;",
            (task_id,),
            fetch=True,
        )
        if not rows:
            return None
        return rows[0].get("status")

    def ensure_reset_request_table(self):
        """內環或外環中央台讀這張表來重置。建立失敗時保留原本的資料庫連線。"""
        if not self.conn:
            return False
        query = """
        CREATE TABLE IF NOT EXISTS reset_requests (
            id SERIAL PRIMARY KEY,
            task_id INTEGER,
            room_id TEXT,
            requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            status TEXT NOT NULL DEFAULT 'pending'
        );
        """
        try:
            with self.conn.cursor() as cur:
                cur.execute(query)
            self.conn.commit()
            return True
        except Exception as exc:
            print(f"❌ 重置請求表建立失敗: {exc}")
            try:
                self.conn.rollback()
            except Exception:
                pass
            return False

    def get_vehicle_status_snapshot(self):
        """讀中央台寫下的車子狀態。沒有這張表或查詢失敗時，不改去問車子。"""
        query = """
        SELECT connected, state_text, mission_text,
               EXTRACT(EPOCH FROM (NOW() - updated_at)) AS age_seconds
        FROM vehicle_status_snapshot
        WHERE id = 1;
        """
        try:
            rows = self._execute_query(query, fetch=True)
        except Exception as exc:
            print(f"❌ 讀取中央台車子狀態失敗: {exc}")
            return interpret_vehicle_snapshot(None)
        if not rows:
            return interpret_vehicle_snapshot(None)
        return interpret_vehicle_snapshot(rows[0])

    def insert_reset_request(self, task_id, room_id):
        if not self.ensure_reset_request_table():
            raise Exception("無法建立重置請求表")
        self._execute_query(
            """
            INSERT INTO reset_requests (task_id, room_id)
            VALUES (%s, %s);
            """,
            (task_id, room_id),
            commit=True,
        )

    # =========================
    # 房間心跳更新
    # =========================
    def update_room_heartbeat(self, room_id):
        query = """
        INSERT INTO room_heartbeat (room_id, last_heartbeat)
        VALUES (%s, NOW())
        ON CONFLICT (room_id)
        DO UPDATE SET last_heartbeat = NOW();
        """
        params = (room_id,)
        self._execute_query(query, params, commit=True)
        # print(f"✅ 房間 {room_id} 心跳已更新。")

    # =========================
    # 標記房間異常狀態
    # =========================
    def mark_room_error(self, room_id, error_type):
        """標記房間異常狀態（DB/API 故障）"""
        query = """
        INSERT INTO room_heartbeat (room_id, error_status, last_heartbeat)
        VALUES (%s, %s, NOW())
        ON CONFLICT (room_id)
        DO UPDATE SET error_status = %s, last_heartbeat = NOW();
        """
        params = (room_id, error_type, error_type)
        try:
            self._execute_query(query, params, commit=True)
            print(f"✅ 房間 {room_id} 標記為 {error_type}")
        except Exception as e:
            print(f"❌ 標記房間異常失敗: {e}")

    # =========================
    # 清除房間異常狀態
    # =========================
    def clear_room_error(self, room_id):
        """清除房間異常狀態（DB/API 恢復）"""
        query = """
        UPDATE room_heartbeat 
        SET error_status = NULL, last_heartbeat = NOW()
        WHERE room_id = %s;
        """
        params = (room_id,)
        try:
            self._execute_query(query, params, commit=True)
            # print(f"✅ 房間 {room_id} 異常已清除")
        except Exception as e:
            pass  # 靜默處理，不洗版

    
    # =========================
    # 讀取Master API狀態
    # =========================
    def get_room_error(self, room_id):
        query ="""
          SELECT error_status
          FROM room_heartbeat
          WHERE room_id = %s
        """
        params = (room_id,)
        try:
            result = self._execute_query(query, params, fetch=True)
            if not result:
                return None

            row = result[0]

            # ⭐ 跟你其他 function 風格一致（安全寫法）
            return row["error_status"] if isinstance(row, dict) else row[0]

        except Exception as e:
            print(f"❌ 查詢房間異常狀態失敗: {e}")
            return None
        
    # =========================
    # 讀取手術室用function
    # =========================
    def get_ui_locations(self):
        """
        從 DB 讀取下拉選單資料

        ✔ 只讀 display_name + mir_code
        ✔ 依 display_name 排序（UI 會比較好看）
        """

        sql = """
        SELECT display_name, mir_code, room_id
        FROM ui_locations
        ORDER BY display_name;
        """
        return self._execute_query(sql, fetch=True)
    

    def get_ui_missions(self):
        """
        從 DB 讀取下拉選單資料

        ✔ 只讀 display_name + mir_code
        ✔ 依 display_name 排序（UI 會比較好看）
        """

        sql = """
        SELECT display_name, mir_code
        FROM ui_missions
        ORDER BY display_name;
        """
        return self._execute_query(sql, fetch=True)
    

def should_request_ring_reset(status, env_name):
    """任務已經送上車子時，請目前選到的內環或外環中央台重置。"""
    return status == "Executing" and env_name in ("內環", "外環")


VEHICLE_STATUS_MAX_AGE_SECONDS = 15


def interpret_vehicle_snapshot(row, max_age_seconds=VEHICLE_STATUS_MAX_AGE_SECONDS):
    """中央台超過 15 秒沒更新，手術室就當作還沒取得，不再自己問車子。"""
    empty = {"fresh": False, "connected": False, "state_text": "", "mission_text": ""}
    if not isinstance(row, dict):
        return empty
    try:
        age_seconds = float(row.get("age_seconds"))
    except (TypeError, ValueError):
        return empty
    if age_seconds < 0 or age_seconds > max_age_seconds:
        return empty
    return {
        "fresh": True,
        "connected": bool(row.get("connected")),
        "state_text": str(row.get("state_text") or ""),
        "mission_text": str(row.get("mission_text") or ""),
    }


# =========================
#    建立任務 helper
# =========================
def create_new_db_task(db, start_place, destination, mission, room_id):

    new_id = db.add_new_task(
        start_place,
        destination,
        mission,
        room_id
    )

    print("✅ 新任務建立:", new_id)

    return new_id







# =========================
#    測試
# =========================
# if __name__ == "__main__":

#     db = TaskDBManager(DB_CONFIG)
#     db.connect()
    

#     # # 新增任務
#     # create_new_db_task(
#     #     db,
#     #     "櫃台",
#     #     "華陀會議室",
#     #     "Demo_器械運送"
#     # )


#     db.delete_task(641)


#     # 查詢任務
#     task = db.get_latest_task_for_room("OR01")

#     print("最新任務:", task)

#     db.close()
