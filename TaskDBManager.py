import time

import psycopg2
from datetime import datetime, timedelta
from psycopg2.extras import execute_values
# 新連線最多等 3 秒。已建立的查詢仍走原本的連線；心跳輪詢另開短連線，避免拖住主畫面。
DB_CONNECT_TIMEOUT_SECONDS = 3


class TaskDBManager:
    """
    用於管理 MiR 任務佇列 (tasks) 資料表的類別。
    封裝了所有與 PostgreSQL 的連線和操作。
    """
    def __init__(self, db_config):
        # 你的資料庫連線設定
        self.db_config = db_config
        self.conn = None
        # 用於跟踪心跳時間戳是否更新（檢測離線）
        self.room_heartbeat_cache = {}  # {'OR01': {'last_ts': timestamp, 'no_update_count': 0}, ...}

    # --- 資料庫連線與關閉 ---
    def _connect_kwargs(self):
        config = dict(self.db_config)
        config.setdefault("connect_timeout", DB_CONNECT_TIMEOUT_SECONDS)
        return config

    def connect(self):
        """嘗試連線到 PostgreSQL"""
        try:
            self.conn = psycopg2.connect(**self._connect_kwargs())
            print("✅ 成功連線到 PostgreSQL 任務資料庫。")
            self.ensure_reset_request_table()
            self.ensure_vehicle_status_snapshot_table()
            return True
        except Exception as e:
            print(f"❌ 連線失敗: {e}")
            self.conn = None
            return False

    def close(self):
        """關閉資料庫連線"""
        if self.conn:
            self.conn.close()
            print("連線已關閉。")

    # 執行 SQL 查詢
    def _execute_query(self, query, params=None, fetch=False, commit=False):
        """執行 SQL 查詢的內部方法"""
        if not self.conn:
            # 嘗試重新連線 (增強健壯性)
            if not self.connect():
                print("錯誤: 資料庫連線無效。")
                return [] if fetch else None
            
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
            self.conn.rollback() # 發生錯誤時回滾，取消任何尚未 commit 的變動(像是執行了一半的交易被撤銷)
            return [] if fetch else None

    # 批次執行 SQL
    def _execute_batch(self, sql_template, data_list):
        """
        使用 execute_values 高效地執行批次插入。
        sql_template: 帶有 VALUES %s 的 SQL 模板。
        data_list: 要插入的 (sequence, start_point, ...) 數據列表。
        """
        if not self.conn:
            if not self.connect():
                print("錯誤: 資料庫連線無效，批次操作失敗。")
                return False
                
        try:
            with self.conn.cursor() as cur:
                execute_values(cur, sql_template, data_list)
                self.conn.commit()
                return True
                
        except Exception as e:
            print(f"❌ SQL 批次操作失敗: {e}")
            self.conn.rollback()
            return False


    # --- 核心任務排程功能 (供 PySide6 GUI 使用) ---
    #-------------------------------------新增系列---------------------------------------------#
    def add_new_task(self, start_point: str, target_point: str, content: str = "", room_id:str | None = None):
        """
        新增一個任務到佇列中， sequence 會自動設為目前的最後一個。
        """
        # 1. 取得task table目前最大的 sequence 值
        # 使用 COALESCE 確保如果表格為空，MAX(sequence) 傳回 0
        max_seq_query = "SELECT COALESCE(MAX(sequence), 0) FROM tasks WHERE status IN ('Pending', 'Executing');"
        result = self._execute_query(max_seq_query, fetch=True)
        # 如果查詢成功，將 sequence 設為 Max + 1，否則設為 1
        next_sequence = result[0]['coalesce'] + 1 if result and result[0]['coalesce'] is not None else 1
        
        # 2. 插入新任務
        # 注意: 我們只傳入 sequence, start_point, target_point, mission_content
        # 其他欄位 (id, status, mir_command_sent, created_at) 會使用資料庫的 DEFAULT 值
        if room_id:
            insert_query = """
            INSERT INTO tasks 
            (sequence, start_point, target_point, mission_content, room_id)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id; -- 返回新增任務的 ID (可選) 這是 PostgreSQL (Postgres) 資料庫特有的強大功能
            """
            params = (
                next_sequence,  # 來自步驟 1 計算出來的數值
                start_point, 
                target_point, 
                content,
                room_id
            )
        else:
            insert_query = """
            INSERT INTO tasks 
            (sequence, start_point, target_point, mission_content)
            VALUES (%s, %s, %s, %s)
            RETURNING id;
            """
            params = (next_sequence, start_point, target_point, content)

        # 💥 關鍵修正 A: 呼叫 _execute_query 時，設定 fetch=True 來獲取 RETURNING 的結果
        # 💥 關鍵修正 B: 將回傳值賦給 rows 變數
        rows = self._execute_query(insert_query, params, fetch=True, commit=True)
        
        # 3. 處理回傳的 ID
        if rows and 'id' in rows[0]:
            new_id = rows[0]['id']
            print(f"✅ 新增任務成功，Sequence: {next_sequence} ({start_point} -> {target_point}), DB ID: {new_id}")
            # 💥 關鍵修正 C: 回傳 new_id
            return new_id
        else:
            # 即使 DB 操作成功，如果沒有獲取到 ID，則視為失敗或邏輯異常
            print(f"❌ 警告：新增任務成功，但無法獲取返回的 ID。")
            # 由於 DB 寫入已成功 (commit=True)，我們將讓它繼續運行
            # 但為了滿足外部的 `if new_id` 檢查，我們返回 None (如果獲取 ID 失敗)
            return None
        
    def emergency_insert_task(
        self,
        start_point: str,
        target_point: str,
        content: str = "",
        room_id: str | None = None,
    ):
        """
        緊急插單：將新任務插入 sequence 極小值，然後呼叫重排序確保它排在第一位 (sequence=1)。
        """
        try:
            if room_id:
                insert_query = """
                INSERT INTO tasks 
                (sequence, start_point, target_point, mission_content, room_id)
                VALUES (0, %s, %s, %s, %s)
                RETURNING id; -- 返回新增任務的 ID (可選) 這是 PostgreSQL (Postgres) 資料庫特有的強大功能
                """
                params = (start_point, target_point, content, room_id)
            else:
                insert_query = """
                INSERT INTO tasks 
                (sequence, start_point, target_point, mission_content)
                VALUES (0, %s, %s, %s)
                RETURNING id; -- 返回新增任務的 ID (可選) 這是 PostgreSQL (Postgres) 資料庫特有的強大功能
                """
                params = (start_point, target_point, content)

             # 執行插入，但暫不提交 (commit=False)
            rows = self._execute_query(insert_query, params, fetch=True, commit=False)

            if not rows or 'id' not in rows[0]:
                # 如果插入失敗，直接返回 None，並假設 _execute_query 會處理回滾
                print("❌ 插入緊急任務失敗。")
                return None
                
            new_id = rows[0]['id']

            # 2. 呼叫重排序函式，將所有未完成任務的 sequence 重新編號
            # 由於新任務的 sequence 是 0，它將會被重新編號為 1。
            print("💡 正在執行任務重排序...")
            # 注意: 你的 _resequence_pending_tasks 裡面應該有 commit=True
            self._resequence_pending_tasks() 

            # 3. 返回新任務 ID
            print(f"🚨 緊急插單成功，DB ID: {new_id}，已重排序。")
            return new_id


        except Exception as e:
            # 錯誤處理
            print(f"❌ 緊急插單操作失敗: {e}")
            return None



    def add_batch_tasks(self, missions_list):
        """
        一次性將多個任務批次插入資料庫 (高效)。
        missions_list 格式: [(start_point, target_point, mission_content), ...]
        """
        if not missions_list:
            return True # 沒有任務要新增，視為成功
            
        try:
            # 1. 獲取當前最大的 sequence 號碼
            # 由於我們要取結果，這裡使用 fetch=True
            max_seq_result = self._execute_query("SELECT MAX(sequence) FROM public.tasks;", fetch=True)
            
            # 提取 MAX(sequence) 的值。max_seq_result 是一個 [{'max': N}] 的列表
            if max_seq_result and max_seq_result[0]['max'] is not None:
                last_sequence = max_seq_result[0]['max']
            else:
                last_sequence = -1
                
            # 2. 準備數據：為每個任務計算 sequence 號碼，並添加預設值
            data_to_insert = []
            for i, (start, target, content) in enumerate(missions_list):
                new_sequence = last_sequence + i + 1
                data_to_insert.append((
                    new_sequence,          # sequence (INT)
                    start,                 # start_point (Varying)
                    target,                # target_point (Varying)
                    content,               # mission_content (Varying)
                    'Pending',             # status (Varying)
                    False                  # mir_command_sent (Boolean)
                ))
                
            # 3. 構建 SQL 模板並執行批次插入
            cols = "(sequence, start_point, target_point, mission_content, status, mir_command_sent)"
            sql_template = f"INSERT INTO public.tasks {cols} VALUES %s;"
            
            # 呼叫新的內部批次執行方法
            return self._execute_batch(sql_template, data_to_insert)
            
        except Exception as e:
            print(f"❌ 任務批次處理錯誤: {e}")
            return False

    #-------------------------------------同步到資料庫系列---------------------------------------#
    def publish_ui_locations(self, location_rows):
        """
        以 site config 整理出的 projection 全量發佈 ui_locations。

        R07 前提是同一時間只服務單一 site，因此可直接以全量覆蓋方式
        清掉歷史髒資料，避免舊 display_name 或缺 room_id 的資料殘留。
        """
        normalized_rows = [
            (display_name, mir_code, room_id)
            for display_name, mir_code, room_id in location_rows
            if display_name and mir_code and room_id
        ]

        try:
            delete_query = "DELETE FROM ui_locations;"
            self._execute_query(delete_query, commit=True)

            if not normalized_rows:
                print("ui_locations 已清空；目前 site config 沒有可發佈的 location")
                return True

            sql_template = """
            INSERT INTO ui_locations (display_name, mir_code, room_id)
            VALUES %s;
            """

            success = self._execute_batch(sql_template, normalized_rows)

            if success:
                print(f"ui_locations 發佈完成，共 {len(normalized_rows)} 筆")
            else:
                print("ui_locations 發佈失敗")

            return success

        except Exception as e:
            print(f"發佈 ui_locations 發生錯誤: {e}")
            return False

    def sync_ui_locations(self, combo_data_list):
        """
        同步主控的下拉選單資料到 DB（安全版）

        ✔ 不會刪資料
        ✔ 不會覆蓋 room_id
        ✔ 只更新 mir_code
        """

        if not combo_data_list:
            print("⚠️ 沒有 UI 資料可同步")
            return False

        try:
            data_to_insert = [
                (display_name, mir_code)
                for display_name, mir_code in combo_data_list
            ]

            sql_template = """
            INSERT INTO ui_locations (display_name, mir_code)
            VALUES %s
            ON CONFLICT (display_name)
            DO UPDATE SET mir_code = EXCLUDED.mir_code;
            """

            success = self._execute_batch(sql_template, data_to_insert)

            if success:
                print(f"✅ UI locations 同步完成（UPSERT），共 {len(data_to_insert)} 筆")
            else:
                print("❌ UI locations 同步失敗")

            return success

        except Exception as e:
            print(f"❌ 同步 UI locations 發生錯誤: {e}")
            return False
            
    def sync_ui_missions(self, combo_data_list):
        """
        同步主控的下拉選單資料到 DB
        combo_data_list: [(display_name, mir_code), ...]
        """
        if not combo_data_list:
            print("⚠️ 沒有 UI 資料可同步")
            return False

        try:
            # 1️⃣ 清空舊資料（最簡單策略）
            delete_query = "DELETE FROM ui_missions;"
            self._execute_query(delete_query, commit=True)

            # 2️⃣ 批次插入（用你已經寫好的 batch function）
            data_to_insert = [
                (display_name, mir_code)
                for display_name, mir_code in combo_data_list
            ]

            sql_template = """
            INSERT INTO ui_missions (display_name, mir_code)
            VALUES %s;
            """

            success = self._execute_batch(sql_template, data_to_insert)

            if success:
                print(f"✅ UI locations 同步完成，共 {len(data_to_insert)} 筆")
            else:
                print("❌ UI locations 同步失敗")

            return success

        except Exception as e:
            print(f"❌ 同步 UI locations 發生錯誤: {e}")
            return False


    #-------------------------------------讀取系列---------------------------------------------#

    def get_pending_tasks(self):
        """
        取得所有「待執行」和「執行中」的任務，並依 sequence 排序 (隊伍順序)。
        用於填充 GUI 的 QTableWidget (實現「掛號清單」)。
        """
        query = """
        SELECT id, sequence, start_point, target_point, mission_content, status, room_id, mq_id
        FROM tasks 
        WHERE status IN ('Pending', 'Executing') 
        ORDER BY sequence ASC;
        """
        # 注意: 此處返回的是 List of Dicts，方便在 PySide6 中迭代填充 QTableWidget
        return self._execute_query(query, fetch=True)
    
    def get_currently_executing_task(self):
        query = """
        SELECT id, sequence, start_point, target_point, mission_content, status, mq_id, room_id
        FROM tasks 
        WHERE status = 'Executing'
        ORDER BY sequence ASC
        LIMIT 1;
        """
        result = self._execute_query(query, fetch=True)
        return result[0] if result else None

    
    def get_highest_priority_task(self):
        query = """
        SELECT id, sequence, start_point, target_point, mission_content, status
        FROM tasks 
        WHERE status = 'Pending'
        ORDER BY sequence ASC
        LIMIT 1;
        """
        return self._execute_query(query, fetch=True)

    def _normalize_statistics_limit(self, limit, default=None):
        """Validate Top N style limits so dashboard queries stay predictable."""
        if limit is None:
            return default
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("limit must be a positive integer or None")
        return limit

    def _build_limit_clause(self, limit, default=None):
        normalized_limit = self._normalize_statistics_limit(limit, default=default)
        if normalized_limit is None:
            return "", None
        return "LIMIT %s", (normalized_limit,)

    def _task_created_at_filter(self, start_at=None, end_at=None):
        """依 tasks.created_at 產生可選的監控區間條件。未指定時不過濾。"""
        clauses = []
        params = []
        if start_at is not None:
            clauses.append("created_at >= %s")
            params.append(start_at)
        if end_at is not None:
            clauses.append("created_at <= %s")
            params.append(end_at)
        if not clauses:
            return "", tuple()
        return "WHERE " + " AND ".join(clauses), tuple(params)

    def _normalize_group_label(self, value):
        if value is None:
            return "(未填寫)"

        text = str(value).strip()
        return text if text else "(未填寫)"

    def _normalize_task_count(self, value):
        if value is None:
            return 0
        return int(value)

    def get_task_status_summary(self, start_at=None, end_at=None):
        """
        回傳目前 tasks 保留資料的狀態摘要。

        備註:
        - Pending / Executing 較接近即時佇列狀態。
        - Completed / Aborted / Total 反映目前資料表保留中的累積資料。
        - start_at / end_at 有值時只統計該 created_at 區間。
        """
        where_sql, where_params = self._task_created_at_filter(start_at, end_at)
        query = f"""
        SELECT status, COUNT(*) AS task_count
        FROM tasks
        {where_sql}
        GROUP BY status;
        """
        rows = self._execute_query(
            query, params=where_params or None, fetch=True
        ) or []

        summary = {
            "pending_count": 0,
            "executing_count": 0,
            "completed_count": 0,
            "aborted_count": 0,
            "active_count": 0,
            "finished_count": 0,
            "other_status_count": 0,
            "total_count": 0,
            "status_breakdown": {},
        }
        canonical_status_map = {
            "Pending": "pending_count",
            "Executing": "executing_count",
            "Completed": "completed_count",
            "Aborted": "aborted_count",
        }

        for row in rows:
            status = self._normalize_group_label(row.get("status"))
            task_count = self._normalize_task_count(row.get("task_count"))

            summary["status_breakdown"][status] = task_count
            summary["total_count"] += task_count

            summary_key = canonical_status_map.get(status)
            if summary_key:
                summary[summary_key] += task_count
            else:
                summary["other_status_count"] += task_count

        summary["active_count"] = (
            summary["pending_count"] + summary["executing_count"]
        )
        summary["finished_count"] = (
            summary["completed_count"] + summary["aborted_count"]
        )
        return summary

    def get_task_volume_by_mission(self, limit=None, start_at=None, end_at=None):
        limit_clause, limit_params = self._build_limit_clause(limit)
        where_sql, where_params = self._task_created_at_filter(start_at, end_at)
        params = where_params + (limit_params or tuple())
        mission_expr = "COALESCE(NULLIF(BTRIM(mission_content), ''), '(未填寫)')"
        query = f"""
        SELECT {mission_expr} AS mission_content, COUNT(*) AS task_count
        FROM tasks
        {where_sql}
        GROUP BY {mission_expr}
        ORDER BY COUNT(*) DESC, mission_content ASC
        {limit_clause};
        """
        rows = self._execute_query(query, params=params or None, fetch=True) or []
        return [
            {
                "mission_content": self._normalize_group_label(
                    row.get("mission_content")
                ),
                "task_count": self._normalize_task_count(row.get("task_count")),
            }
            for row in rows
        ]

    def get_task_start_hotspots(self, limit=10, start_at=None, end_at=None):
        limit_clause, limit_params = self._build_limit_clause(limit, default=10)
        where_sql, where_params = self._task_created_at_filter(start_at, end_at)
        params = where_params + (limit_params or tuple())
        start_expr = "COALESCE(NULLIF(BTRIM(start_point), ''), '(未填寫)')"
        query = f"""
        SELECT {start_expr} AS start_point, COUNT(*) AS task_count
        FROM tasks
        {where_sql}
        GROUP BY {start_expr}
        ORDER BY COUNT(*) DESC, start_point ASC
        {limit_clause};
        """
        rows = self._execute_query(query, params=params or None, fetch=True) or []
        return [
            {
                "start_point": self._normalize_group_label(row.get("start_point")),
                "task_count": self._normalize_task_count(row.get("task_count")),
            }
            for row in rows
        ]

    def get_task_target_hotspots(self, limit=10, start_at=None, end_at=None):
        limit_clause, limit_params = self._build_limit_clause(limit, default=10)
        where_sql, where_params = self._task_created_at_filter(start_at, end_at)
        params = where_params + (limit_params or tuple())
        target_expr = "COALESCE(NULLIF(BTRIM(target_point), ''), '(未填寫)')"
        query = f"""
        SELECT {target_expr} AS target_point, COUNT(*) AS task_count
        FROM tasks
        {where_sql}
        GROUP BY {target_expr}
        ORDER BY COUNT(*) DESC, target_point ASC
        {limit_clause};
        """
        rows = self._execute_query(query, params=params or None, fetch=True) or []
        return [
            {
                "target_point": self._normalize_group_label(row.get("target_point")),
                "task_count": self._normalize_task_count(row.get("task_count")),
            }
            for row in rows
        ]

    def get_task_route_hotspots(self, limit=10, start_at=None, end_at=None):
        limit_clause, limit_params = self._build_limit_clause(limit, default=10)
        where_sql, where_params = self._task_created_at_filter(start_at, end_at)
        params = where_params + (limit_params or tuple())
        start_expr = "COALESCE(NULLIF(BTRIM(start_point), ''), '(未填寫)')"
        target_expr = "COALESCE(NULLIF(BTRIM(target_point), ''), '(未填寫)')"
        query = f"""
        SELECT
            {start_expr} AS start_point,
            {target_expr} AS target_point,
            COUNT(*) AS task_count
        FROM tasks
        {where_sql}
        GROUP BY {start_expr}, {target_expr}
        ORDER BY COUNT(*) DESC, start_point ASC, target_point ASC
        {limit_clause};
        """
        rows = self._execute_query(query, params=params or None, fetch=True) or []
        return [
            {
                "start_point": self._normalize_group_label(row.get("start_point")),
                "target_point": self._normalize_group_label(row.get("target_point")),
                "route_label": (
                    f"{self._normalize_group_label(row.get('start_point'))} -> "
                    f"{self._normalize_group_label(row.get('target_point'))}"
                ),
                "task_count": self._normalize_task_count(row.get("task_count")),
            }
            for row in rows
        ]



    #-------------------------------------更新系列---------------------------------------------#

    def update_task_mq_id(self, task_id: int, mq_id: int):
        query = "UPDATE tasks SET mq_id = %s WHERE id = %s;"
        params = (mq_id, task_id)
        self._execute_query(query, params, commit=True)
        print(f"✅ 任務 ID {task_id} 已綁定 mq_id={mq_id}")


    
    def update_task_status(self, task_id: int, new_status: str, command_sent: bool = None):
        """
        更新特定任務的狀態 (例如從 Pending 變成 Executing 或 Completed)。
        """
        if new_status == "Completed":
            # 這是關鍵修正：Completed 任務必須強制將 sequence 設為 0
            # 只有在明確傳入 command_sent 時才更新
            if command_sent is not None:
                query = "UPDATE tasks SET status = %s, mir_command_sent = %s, sequence = 0 WHERE id = %s;"
                params = (new_status, command_sent, task_id)
            else:
                query = "UPDATE tasks SET status = %s, sequence = 0 WHERE id = %s;"
                params = (new_status, task_id)
        else:
            if command_sent is not None:
                query = "UPDATE tasks SET status = %s, mir_command_sent = %s WHERE id = %s;"
                params = (new_status, command_sent, task_id)
            else:
                query = "UPDATE tasks SET status = %s WHERE id = %s;"
                params = (new_status, task_id)

        self._execute_query(query, params, commit=True)
        print(f"✅ 任務 ID {task_id} 狀態更新為 {new_status}")

        # 新增的關鍵邏輯 - 僅在任務完成後執行重編號
        if new_status == "Completed":
            self._resequence_pending_tasks() 
            print("🔧 任務隊列重編號完成。")

    def transition_task_status(self, task_id: int, from_status: str, to_status: str, command_sent: bool = None):
        """Transition a task only if it is still in the expected state."""
        if to_status == "Completed":
            if command_sent is not None:
                query = """
                UPDATE tasks
                SET status = %s, mir_command_sent = %s, sequence = 0
                WHERE id = %s AND status = %s
                RETURNING id;
                """
                params = (to_status, command_sent, task_id, from_status)
            else:
                query = """
                UPDATE tasks
                SET status = %s, sequence = 0
                WHERE id = %s AND status = %s
                RETURNING id;
                """
                params = (to_status, task_id, from_status)
        else:
            if command_sent is not None:
                query = """
                UPDATE tasks
                SET status = %s, mir_command_sent = %s
                WHERE id = %s AND status = %s
                RETURNING id;
                """
                params = (to_status, command_sent, task_id, from_status)
            else:
                query = """
                UPDATE tasks
                SET status = %s
                WHERE id = %s AND status = %s
                RETURNING id;
                """
                params = (to_status, task_id, from_status)

        rows = self._execute_query(query, params, fetch=True, commit=True)
        updated = bool(rows)

        if updated:
            print(f"Transitioned task ID {task_id}: {from_status} -> {to_status}")
            if to_status == "Completed":
                self._resequence_pending_tasks()
                print("Resequenced pending tasks after completion.")

        return updated

    def _resequence_pending_tasks(self):
        """
        重新編號所有狀態不是 'Completed' 的任務，確保 sequence 從 1 開始連續。
        """
        # 這是 PostgreSQL 的一個高級用法，用於批量更新並重編序號
        # 它會選出所有未完成的任務，並為它們分配一個新的 row_number (即 1, 2, 3...)
        resequence_query = """
        WITH ordered_tasks AS (
            SELECT 
                id,
                ROW_NUMBER() OVER (ORDER BY sequence ASC) as new_sequence
            FROM tasks
            WHERE status IN ('Pending', 'Executing') -- 只對未完成的任務重編號
        )
        UPDATE tasks AS t
        SET sequence = ot.new_sequence
        FROM ordered_tasks AS ot
        WHERE t.id = ot.id;
        """
        self._execute_query(resequence_query, commit=True)

    def delete_task(self, task_id: int):
        """
        刪除任務。Executing 狀態禁止刪除，回傳 False；成功刪除回傳 True。
        """
        status_rows = self._execute_query(
            "SELECT status FROM tasks WHERE id = %s;",
            (task_id,),
            fetch=True,
        )
        if status_rows and status_rows[0].get("status") == "Executing":
            print(f"⚠️ 任務 ID {task_id} 為 Executing，禁止刪除。")
            return False

        query = "DELETE FROM tasks WHERE id = %s;"
        params = (task_id,)
        self._execute_query(query, params, commit=True)
        print(f"✅ 任務 ID {task_id} 已刪除。")
        return True

    def ensure_reset_request_table(self):
        """手術室取消執行中任務時寫入的請求表。舊版中央台不讀它，不影響原任務流程。"""
        query = """
        CREATE TABLE IF NOT EXISTS reset_requests (
            id SERIAL PRIMARY KEY,
            task_id INTEGER,
            room_id TEXT,
            requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            status TEXT NOT NULL DEFAULT 'pending'
        );
        """
        self._execute_query(query, commit=True)

    def get_pending_reset_request(self):
        query = """
        SELECT id, task_id, room_id
        FROM reset_requests
        WHERE status = 'pending'
        ORDER BY id ASC
        LIMIT 1;
        """
        rows = self._execute_query(query, fetch=True)
        return rows[0] if rows else None

    def claim_reset_request(self, request_id):
        """把一筆 pending 改成 processing。已被領走時回傳 False，避免重置兩次。"""
        query = """
        UPDATE reset_requests
        SET status = 'processing'
        WHERE id = %s AND status = 'pending'
        RETURNING id;
        """
        rows = self._execute_query(query, (request_id,), fetch=True, commit=True)
        return bool(rows)

    def finish_reset_request(self, request_id, status):
        if status not in ("done", "failed"):
            raise ValueError(f"不支援的重置請求狀態: {status}")
        query = """
        UPDATE reset_requests
        SET status = %s
        WHERE id = %s;
        """
        self._execute_query(query, (status, request_id), commit=True)

    def ensure_vehicle_status_snapshot_table(self):
        """手術室只讀這一列。中央台把已經問到的車子狀態寫在這裡。"""
        query = """
        CREATE TABLE IF NOT EXISTS vehicle_status_snapshot (
            id SMALLINT PRIMARY KEY,
            connected BOOLEAN NOT NULL,
            state_text TEXT,
            mission_text TEXT,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
        self._execute_query(query, commit=True)

    def publish_vehicle_status_snapshot(
        self, connected, state_text, mission_text, min_interval_seconds=2
    ):
        """同一狀態最多 2 秒寫一次；連線結果改變時立刻寫，讓手術室讀到。"""
        payload = (bool(connected), str(state_text or ""), str(mission_text or ""))
        now = time.monotonic()
        cache = getattr(self, "_vehicle_snapshot_cache", None)
        if (
            cache
            and cache["payload"] == payload
            and now - cache["at"] < min_interval_seconds
        ):
            return False
        self.ensure_vehicle_status_snapshot_table()
        query = """
        INSERT INTO vehicle_status_snapshot (
            id, connected, state_text, mission_text, updated_at
        )
        VALUES (1, %s, %s, %s, NOW())
        ON CONFLICT (id) DO UPDATE SET
            connected = EXCLUDED.connected,
            state_text = EXCLUDED.state_text,
            mission_text = EXCLUDED.mission_text,
            updated_at = NOW();
        """
        self._execute_query(query, payload, commit=True)
        self._vehicle_snapshot_cache = {"payload": payload, "at": now}
        return True


    #-------------------------------------房間心跳監控系列---------------------------------------------#
    
    def load_room_heartbeat_rows(self):
        """用心跳專用短連線讀房間列。連不上或查詢超過 3 秒就失敗，不占用任務連線。"""
        query = """
        SELECT room_id, last_heartbeat, error_status
        FROM room_heartbeat
        ORDER BY room_id;
        """
        conn = psycopg2.connect(**self._connect_kwargs())
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SET statement_timeout = 3000")
                cur.execute(query)
                col_names = [desc[0] for desc in cur.description]
                return [dict(zip(col_names, row)) for row in cur.fetchall()]
        finally:
            conn.close()

    def get_all_rooms_online_status(self, results=None):
        """
        查詢所有房間的在線/離線狀態。
        判定邏輯：檢查心跳時間戳是否持續更新
        - 時間戳持續不變 2 次查詢（~20秒）→ 離線
        - 時間戳有新更新 → 在線
        - 首次載入快取時先視為離線，避免 GUI 初始誤顯示為在線
        
        好處：完全規避時間不同步問題，只看有沒有新心跳
        
        回傳:
            List[Dict]: 每個字典包含：
                - room_id: 房間 ID
                - last_heartbeat: 最後一次心跳時間
                - is_online: 是否在線 (True/False)
                - time_since_heartbeat: None（已不used）
        """
        query = """
        SELECT room_id, last_heartbeat, error_status
        FROM room_heartbeat
        ORDER BY room_id;
        """
        if results is None:
            results = self._execute_query(query, fetch=True)

        if not results:
            print("⚠️ 沒有找到任何房間的心跳記錄")
            return []
        
        # 將結果轉換為包含在線狀態的格式
        rooms_status = []
        for row in results:
            room_id = row['room_id']
            current_ts = row['last_heartbeat']
            error_status = row.get('error_status')  # 異常狀態（可能是 None、'DB異常'、'API異常' 等）
            
            # 跟踪時間戳是否更新（不管秒數差多少）
            if room_id not in self.room_heartbeat_cache:
                # 首次載入時先不要直接視為在線，避免 GUI 剛登入就誤判綠燈。
                # 先視為離線，直到後續輪詢觀察到 heartbeat 時間戳有更新，再切換為在線。
                self.room_heartbeat_cache[room_id] = {
                    'last_ts': current_ts,
                    'no_update_count': 2
                }
                is_online = False
            else:
                cached = self.room_heartbeat_cache[room_id]
                if current_ts == cached['last_ts']:
                    # 時間戳沒變，計數 +1
                    cached['no_update_count'] += 1
                    # 連續 2 次沒有更新（約 20 秒），判定為離線
                    is_online = cached['no_update_count'] < 2
                else:
                    # 時間戳有變，說明有新心跳，重置
                    cached['last_ts'] = current_ts
                    cached['no_update_count'] = 0
                    is_online = True
            
            # 判斷異常優先級: 異常 > 離線 > 在線
            if error_status:  # 如果有異常標記
                status_str = f"🟠({error_status})"
            elif is_online:
                status_str = "🟢 線上"
            else:
                status_str = "🔴 離線"
            
            # 🔍 DEBUG
            # print(f"DEBUG: {room_id} | 最後心跳: {current_ts} | 無更新次數: {self.room_heartbeat_cache[room_id]['no_update_count']} | {status_str}")
            
            rooms_status.append({
                'room_id': room_id,
                'last_heartbeat': current_ts,
                'is_online': is_online,
                'error_status': error_status,  # 新增異常狀態
                'time_since_heartbeat': None
            })
        
        return rooms_status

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

# # --- 測試你的 TaskDBManager 類別 (可選) ---
# # DB_CONFIG用途： 這份配置只在你自己單獨運行 TaskDBManager.py 檔案時（例如你之前做的測試）才會被執行。
# if __name__ == '__main__':
#     # *** 請修改成你的資料庫連線資訊！ ***
#     DB_CONFIG = {
#         'user': 'postgres',
#         'host': 'localhost',
#         'database': 'military_mir250_project',
#         'password': '123456',
#         'port': 5432
#     }

#     manager = TaskDBManager(DB_CONFIG)
#     if manager.connect():
#         # # 1. 測試新增任務
#         # manager.add_new_task("櫃台", "實驗室C", "運送文件")
#         # manager.add_new_task("實驗室A", "Lobby區", "取回物品")

#         # 2. 測試查詢待執行任務
#         print("\n--- 待執行任務清單 (初次) ---")
#         tasks = manager.get_pending_tasks()
#         print(tasks)
#         for task in tasks:
#             print(f"ID:{task['id']} | Seq:{task['sequence']} | 狀態:{task['status']} | 內容:{task['mission_content']}")
        
#         # 3. 測試任務完成 (假設第一個任務 ID 是 1)
#         if tasks:
#             first_task_id = tasks[0]['id']
#             # 當 MiR 完成任務後，更新狀態為 Completed
#             manager.update_task_status(first_task_id, 'Completed')

#         # 4. 再次查詢，驗證第一個任務已從清單中「上移/消失」
#         print("\n--- 待執行任務清單 (任務完成後) ---")
#         tasks_after = manager.get_pending_tasks()
#         for task in tasks_after:
#             print(f"ID:{task['id']} | Seq:{task['sequence']} | 狀態:{task['status']} | 內容:{task['mission_content']}")

#     manager.close()
