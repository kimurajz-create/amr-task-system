"""
======================== 系統架構說明 ========================

本程式已全面改為「非同步架構」，避免 UI freeze：

1️⃣ UI Thread（主執行緒）
   - 負責畫面更新（Qt 限制：只能在主執行緒操作 UI）

2️⃣ Worker Thread（QThread）
   - 負責所有「耗時操作」
     ✔ API 呼叫（MiR）
     ✔ DB 查詢 / 寫入

3️⃣ Signal 機制
   - Worker 執行完 → 回傳資料 → 主執行緒更新 UI

------------------------------------------------------------

⚠️ 重要原則：
👉 UI 不可在 thread 中操作
👉 DB / API 不可在 UI thread 執行

------------------------------------------------------------

目前已處理：
✔ API 非同步（dropdown）
✔ DB 非同步（新增任務）
✔ polling 非同步（避免 UI 卡住）
✔ thread lifecycle 管理（避免 QThread destroyed error）

============================================================
"""
import winsound
import os
import sys
import json
import re
import functions
from desktop_TaskDBManager import (
    TaskDBManager,
    create_new_db_task,
    should_request_ring_reset,
)
from ui_desk_client import Ui_MainWindow
from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QTableWidget, QWidget,QLabel,QLineEdit,QListWidget,
    QPushButton, QVBoxLayout, QMessageBox, QCompleter,QInputDialog,QComboBox,
    QLabel, QScrollArea, QFrame, QTableWidgetItem,QHeaderView,QHBoxLayout,QSizePolicy,
    QListWidgetItem,QGraphicsView, QGraphicsScene, QGraphicsProxyWidget,QToolBar,QMenu,
    QWidgetAction,QToolButton,
)
from PySide6.QtGui import (
    QPixmap, QPainter, QPen, QIcon, QPalette, 
    QColor, QMouseEvent,QBrush,QWheelEvent
)
from PySide6.QtCore import (
    QTimer, QDateTime, Qt,QSize,Signal,QEvent,QPoint,QRect
)

from PySide6.QtCore import QThread, Signal

# from desktop_config import (
#     DB_CONFIG,
#     USER_LOCATION_MAP,
#     USER_MISSION_GROUP_MAP,
#     REQUIRED_MISSION_CODES,
#     POLL_INTERVAL,
#     room_id,
# )

import ui_desk_client
print(ui_desk_client.__file__)

# 車子狀態每 8 秒查一次，單次逾時 3 秒。不跟中央台的 0.3 秒地圖輪詢。
VEHICLE_POLL_MS = 8000

ROOM_TASK_STATUS_ZH = {
    "Pending": "等待中",
    "Executing": "執行中",
    "Completed": "已完成",
    "Aborted": "已中止",
}

VEHICLE_STATE_ZH = {
    "Starting": "啟動中",
    "ShuttingDown": "關機中",
    "Ready": "就緒",
    "Pause": "暫停",
    "Executing": "執行中",
    "Aborted": "已中止",
    "GoalReached": "已到達",
    "Docked": "已對接",
    "Docking": "對接中",
    "EmergencyStop": "緊急停止",
    "ManualControl": "手動控制",
    "Error": "錯誤",
}

VEHICLE_MISSION_ZH = (
    ("Waiting for obstacles to be removed", "等待障礙物移除"),
    ("Waiting for new missions", "等待新任務"),
    ("Waiting for MiR to finish the task", "等待機器人完成任務"),
    ("Emergency stop", "緊急停止"),
    ("Charging", "充電中"),
    ("Obstacle detected", "偵測到障礙物"),
)


def format_room_task_line(task, queue):
    if not task:
        return "本室任務：目前沒有任務"
    status = ROOM_TASK_STATUS_ZH.get(task.get("status"), task.get("status") or "未知")
    route = f"{task.get('start_point') or '—'} → {task.get('target_point') or '—'}"
    parts = [status, route]
    mission = task.get("mission_content") or ""
    if mission:
        parts.append(mission)
    if task.get("status") in ("Pending", "Executing"):
        rank = queue_rank_for_task(queue, task.get("id"))
        if rank:
            parts.append(f"排第 {rank} 位")
    return "本室任務：" + "｜".join(parts)


def queue_rank_for_task(queue, task_id):
    if not queue or task_id is None:
        return None
    for index, row in enumerate(queue, start=1):
        if row.get("id") == task_id:
            return index
    return None


def format_queue_item(row, index, room_id):
    status = ROOM_TASK_STATUS_ZH.get(row.get("status"), row.get("status") or "未知")
    owner = "本室" if str(row.get("room_id")) == str(room_id) else str(row.get("room_id") or "—")
    route = f"{row.get('start_point') or '—'} → {row.get('target_point') or '—'}"
    mission = row.get("mission_content") or ""
    text = f"{index}. {owner}  {status}  {route}"
    if mission:
        text += f"  {mission}"
    text += f"  #{row.get('id')}"
    return text


def format_vehicle_status_line(state_text, mission_text):
    state = VEHICLE_STATE_ZH.get(state_text, state_text or "未知")
    mission = translate_vehicle_mission(mission_text)
    if mission:
        return f"全車狀態：{state}｜{mission}"
    return f"全車狀態：{state}"


def translate_vehicle_mission(mission_text):
    text = str(mission_text or "").strip()
    if not text:
        return ""
    for source, translated in VEHICLE_MISSION_ZH:
        if source.lower() in text.lower():
            return translated
    return text


class DBWorker(QThread):
    """
    通用 Worker（背景執行緒）

    用途：
    - 將「耗時操作」丟到背景 thread 執行
    - 避免 UI 卡死

    參數：
    - func：要執行的函式（API / DB）
    - args：函式參數

    回傳：
    - finished.emit(result)
    - error.emit(error_message)
    """

    finished = Signal(object)
    error = Signal(str)

    def __init__(self, func, *args):
        super().__init__()
        self.func = func
        self.args = args
        
    def run(self):
        try:
            result = self.func(*self.args)
            self.finished.emit(result)
        except Exception as e:
            self.error.emit(str(e))

class MainWindow(QMainWindow, Ui_MainWindow):

    def __init__(self):
        super().__init__()

        '''
        ===== 系統啟動流程 =====
        MainWindow init
            ↓
        on_env_changed() 被呼叫（初始化環境）
            ↓
        poll_timer.start(...) ← ⭐ 在這裡啟動
            ↓
        每 N 秒 → poll_room_status()
        '''

        # self.env = ENV  # ⭐ 這就是你的環境
        # self.check_env_safety()
        self.startup_check()

        self.CONFIG_MAP = {
            "內環": "inner.json",
            "外環": "outer.json"
        }
        self.is_first_load = True
        self.db_error = False   # ⭐ 加這行
        self.api_error = False  # ⭐ 加這行
        self.setupUi(self)
        self.setup_responsive_layout()
        self.setWindowTitle("台中國軍醫 MiR")

        self.workers = []          # ⭐ 管理所有 thread（避免被 Python GC 回收 → crash）
        self.polling_busy = False  # ⭐ 防止 polling 重疊（避免同時多個 DB 查詢）
        self.vehicle_poll_busy = False
        self._vehicle_generation = 0
        self._vehicle_ok = None

        # ⚠️ 若沒有這兩個：
        # - 會出現 QThread destroyed while running
        # - 或 polling 疊加導致卡頓

        # ===== 通知區 =====
        self.frame_notify.hide()
        self.btn_close_notify.clicked.connect(self.hide_notify)
        self.waiting_dots = 0
        self.waiting_base_text = "等候通知"
        self.waiting_timer = QTimer(self)
        self.waiting_timer.timeout.connect(self.update_waiting_animation)

        # ===== 任務監看 polling =====

        # 記錄狀態變化
        self.last_task_id = None
        self.last_status = None
        self.last_notified_task_id = None
        self.task_snapshot_initialized = False

        # 設定 MiR IP
        functions.MIR_IP = functions.load_ip()

        # 啟動時先顯示等待畫面
        self.hide_notify()

        
        
        # polling timer
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.poll_room_status)

        # ===== 下達任務區 =====
        # signals
        self.btn_add_task_db.clicked.connect(self.on_create_task_db_clicked)
        self.btn_delete_task_db.clicked.connect(self.on_delete_task_db_clicked)
        # 延遲 50 毫秒後只執行一次 self.init_data（通常用在 UI 初始化完成後再跑邏輯），先把畫面抓出來，再去抓資料避免卡頓
        QTimer.singleShot(50, self.init_data)

        # ===== 環境切換 =====
        # 當使用者改變下拉選單時，自動呼叫 on_env_changed
        # 程式啟動時，先用目前選項手動執行一次（初始化環境）
        self.cmb_env.currentTextChanged.connect(self.on_env_changed)
        self.on_env_changed(self.cmb_env.currentText())

    def get_room_display_text(self):
        # 先看設定檔有沒有直接給完整文字。
        # 例如 ROOM_DISPLAY_TEXT = "手術室01"
        # 如果有，就直接用這個值，不再往下組 prefix + number。
        full_text = self.config.get("ROOM_DISPLAY_TEXT")
        if full_text:
            return str(full_text)

        # 如果沒有完整文字，就分開讀前綴和編號。
        # prefix 預設是「手術室」。
        prefix = str(self.config.get("ROOM_DISPLAY_PREFIX", "手術室"))
        number = self.config.get("ROOM_DISPLAY_NUMBER")

        # 如果設定檔沒有給 ROOM_DISPLAY_NUMBER，
        # 就退回去從 ROOM_ID 取尾端數字，例如 OR01 -> 01。
        if number is None:
            room_id = str(self.config.get("ROOM_ID", ""))
            # r"(\\d+)$" 的意思：
            # \\d+  = 一個以上的數字
            # $    = 字串結尾
            # 所以這行是在找 ROOM_ID 最後面的數字
            match = re.search(r"(\d+)$", room_id)
            # 如果有找到數字，就取出找到的內容。
            # 如果沒找到，就整個 ROOM_ID 原樣拿來用。
            number = match.group(1) if match else room_id

        # 最後把 prefix 和 number 串起來，例如「手術室」+「07」=>「手術室07」
        return f"{prefix}{number}"

    def apply_room_display_text(self):
        self.label_5.setText(self.get_room_display_text())

    def get_current_room_default_text(self):
        prefix = str(self.config.get("ROOM_DISPLAY_PREFIX", "手術室"))
        number = self.config.get("ROOM_DISPLAY_NUMBER")

        if number is None:
            room_id = str(self.config.get("ROOM_ID", ""))
            match = re.search(r"(\d+)$", room_id)
            number = match.group(1) if match else room_id

        number_text = str(number).strip()
        if number_text.isdigit():
            number_text = str(int(number_text))

        return f"{prefix}{number_text}"

    def resolve_default_task_value(self, value):
        if value == "${CURRENT_ROOM}":
            return self.get_current_room_default_text()
        return str(value) if value else None

    def set_combobox_default_value(self, combo, expected_text):
        if not expected_text or combo.count() == 0:
            return False

        for index in range(combo.count()):
            if combo.itemText(index) == expected_text:
                combo.setCurrentIndex(index)
                return True

        return False

    def apply_default_task_selection(self):
        default_task = self.config.get("DEFAULT_TASK", {})
        if not isinstance(default_task, dict):
            return

        self.set_combobox_default_value(
            self.cmb_start_point,
            self.resolve_default_task_value(default_task.get("start_point")),
        )
        self.set_combobox_default_value(
            self.cmb_end_point,
            self.resolve_default_task_value(default_task.get("end_point")),
        )
        self.set_combobox_default_value(
            self.cmb_mission,
            self.resolve_default_task_value(default_task.get("mission")),
        )

    def setup_responsive_layout(self):
        """Convert the fixed-geometry UI into layouts that resize with the window."""
        self.central_layout = QVBoxLayout(self.centralwidget)
        self.central_layout.setContentsMargins(12, 12, 12, 12)
        self.central_layout.setSpacing(12)

        top_bar_layout = QHBoxLayout()
        top_bar_layout.setSpacing(12)
        self.lbl_vehicle_light = QLabel("車子連線查詢中")
        self.lbl_vehicle_light.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lbl_vehicle_status = QLabel("全車狀態：查詢中")
        self.lbl_vehicle_status.setWordWrap(True)
        self.lbl_room_task = QLabel("本室任務：查詢中")
        self.lbl_room_task.setWordWrap(True)
        self.lbl_queue_title = QLabel("待執行清單（只讀）")
        self.list_pending_tasks = QListWidget()
        self.list_pending_tasks.setSelectionMode(QListWidget.NoSelection)
        self.list_pending_tasks.setFocusPolicy(Qt.NoFocus)
        self.list_pending_tasks.setEditTriggers(QListWidget.NoEditTriggers)
        self.list_pending_tasks.setMinimumHeight(140)
        for label in (self.lbl_vehicle_status, self.lbl_room_task, self.lbl_queue_title, self.lbl_vehicle_light):
            label.setStyleSheet("color: white; font-size: 16px;")
        self.lbl_queue_title.setStyleSheet("color: white; font-size: 18px;")

        top_bar_layout.addWidget(self.label_5)
        top_bar_layout.addWidget(self.cmb_env)
        top_bar_layout.addStretch(1)
        top_bar_layout.addWidget(self.lbl_vehicle_light)

        self.label_5.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.cmb_env.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

        content_layout = QHBoxLayout()
        content_layout.setSpacing(12)

        self.frame_notify_left.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.frame_notify_right.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        self.frame_notify_right.setMinimumWidth(280)

        self.txt_log.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.txt_log.setMinimumHeight(90)

        left_panel_layout = QVBoxLayout(self.frame_notify_left)
        left_panel_layout.setContentsMargins(24, 24, 24, 24)
        left_panel_layout.addWidget(self.frame_notify, 1)
        left_panel_layout.addWidget(self.lbl_room_task)

        self.frame_notify.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.frame_notify.setMinimumSize(320, 240)

        notify_layout = QVBoxLayout(self.frame_notify)
        notify_layout.setContentsMargins(20, 24, 20, 20)
        notify_layout.setSpacing(16)
        self.lbl_notify_title.setWordWrap(True)
        self.lbl_notify_msg.setWordWrap(True)
        notify_layout.addStretch(1)
        notify_layout.addWidget(self.lbl_notify_title)
        notify_layout.addWidget(self.lbl_notify_msg)

        notify_button_layout = QHBoxLayout()
        notify_button_layout.addStretch(1)
        notify_button_layout.addWidget(self.btn_close_notify)
        notify_button_layout.addStretch(1)
        notify_layout.addStretch(1)
        notify_layout.addLayout(notify_button_layout)

        right_panel_layout = QVBoxLayout(self.frame_notify_right)
        right_panel_layout.setContentsMargins(0, 0, 0, 0)
        right_panel_layout.addWidget(self.groupBox)

        self.groupBox.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        group_layout = QVBoxLayout(self.groupBox)
        group_layout.setContentsMargins(18, 28, 18, 18)
        group_layout.setSpacing(10)

        for widget in (
            self.cmb_start_point,
            self.cmb_end_point,
            self.cmb_mission,
            self.txt_delete_task_id,
        ):
            widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            widget.setMinimumHeight(32)

        self.btn_add_task_db.setMinimumHeight(40)
        self.btn_delete_task_db.setMinimumHeight(32)

        group_layout.addWidget(self.label_2)
        group_layout.addWidget(self.cmb_start_point)
        group_layout.addWidget(self.label_3)
        group_layout.addWidget(self.cmb_end_point)
        group_layout.addWidget(self.label_4)
        group_layout.addWidget(self.cmb_mission)
        group_layout.addWidget(self.btn_add_task_db)
        group_layout.addStretch(1)
        group_layout.addWidget(self.label_6)

        delete_layout = QHBoxLayout()
        delete_layout.setSpacing(10)
        delete_layout.addWidget(self.txt_delete_task_id, 1)
        delete_layout.addWidget(self.btn_delete_task_db)
        group_layout.addLayout(delete_layout)

        status_layout = QHBoxLayout()
        status_layout.setSpacing(12)
        status_layout.addWidget(self.lbl_status_v1)
        status_layout.addWidget(self.lbl_status_v2)

        for label in (self.lbl_status_v1, self.lbl_status_v2):
            label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        right_column_layout = QVBoxLayout()
        right_column_layout.setSpacing(10)
        right_column_layout.addWidget(self.frame_notify_right)
        right_column_layout.addWidget(self.lbl_queue_title)
        right_column_layout.addWidget(self.list_pending_tasks, 1)
        right_column_layout.addLayout(status_layout)

        content_layout.addWidget(self.frame_notify_left, 3)
        content_layout.addLayout(right_column_layout, 2)

        self.central_layout.addLayout(top_bar_layout)
        self.central_layout.addWidget(self.lbl_vehicle_status)
        self.central_layout.addLayout(content_layout, 1)
        self.central_layout.addWidget(self.txt_log)

    # ===== 通知區 =====
    def show_notify(self, title, message):
        self.waiting_timer.stop()
        self.btn_close_notify.setEnabled(True)

        self.lbl_notify_title.setText(title)
        self.lbl_notify_msg.setText(message)

        self.frame_notify.raise_()
        self.frame_notify.show()

        # QApplication.beep()

    def hide_notify(self):
        self.btn_close_notify.setEnabled(False)

        self.lbl_notify_title.setText("🚗 等待車輛")
        self.waiting_dots = 0
        self.lbl_notify_msg.setText(self.waiting_base_text)
        self.waiting_timer.start(400)

        self.frame_notify.show()

    def update_waiting_animation(self):
        dots = "." * self.waiting_dots
        self.lbl_notify_msg.setText(f"{self.waiting_base_text}{dots}")
        self.waiting_dots = (self.waiting_dots + 1) % 4

  
    def load_map_positions_from_db(self, rows):
        """
        UI 更新（從 DB 載入）

        這裡只做：
        ✔ DB 資料 → UI（ComboBox）
        ✔ 不做任何轉換（主控已經處理好）

        參數：
        rows: [(display_name, mir_code), ...]

        ⚠️ 注意：
        - UI 操作只能在主執行緒
        - 不要在這裡打 DB / API
        """

        # 1️⃣ 初始化下拉選單
        self.cmb_start_point.clear()
        self.cmb_end_point.clear()

        user_names_list = []  # 用於自動補完器
        # print("DEBUG rows:", rows[:2])
        # 2️⃣ 塞入 ComboBox（顯示中文，隱藏 mir_code）
        for row in rows:
            display_name = row["display_name"]
            mir_code = row["mir_code"]
            room_id = row.get("room_id")   # ⭐ 不會炸
            # print(f"DEBUG location row: display_name={display_name}, mir_code={mir_code}, room_id={room_id}")

            # ⭐ 核心：只顯示有效地點
            if not room_id:
                continue

            data = {
                "room_id": room_id,
                "mir_code": mir_code
            }

            self.cmb_start_point.addItem(display_name, data)
            self.cmb_end_point.addItem(display_name, data)

            user_names_list.append(display_name)

        # 3️⃣ 設置自動補完器
        if user_names_list:
            completer = QCompleter(user_names_list)
            completer.setCaseSensitivity(Qt.CaseInsensitive)
            self.cmb_start_point.setCompleter(completer)
            self.cmb_end_point.setCompleter(completer)

        self.apply_default_task_selection()
  

    def load_mission_groups_from_db(self, rows):
        """
        UI 更新（從 DB 載入 mission groups）

        這裡只做：
        ✔ DB 資料 → UI（ComboBox）
        ✔ 不做任何轉換（主控已經處理好）

        參數：
        rows: [(display_name, mir_code), ...]

        ⚠️ 注意：
        - UI 操作只能在主執行緒
        - 不要在這裡打 DB / API
        """

        self.cmb_mission.clear()

        user_names_list = []
        # print("DEBUG mission rows:", rows[:2])
        
        for row in rows:
            display_name = row["display_name"]
            mir_code = row["mir_code"]

            self.cmb_mission.addItem(display_name, mir_code)
            user_names_list.append(display_name)

        # 自動補完器
        if user_names_list:
            completer = QCompleter(user_names_list)
            completer.setCaseSensitivity(Qt.CaseInsensitive)
            self.cmb_mission.setCompleter(completer)

        self.apply_default_task_selection()

    def fetch_locations_from_db(self):
        """
        從 DB 取得 UI locations（背景執行）

        回傳：
        [(display_name, mir_code), ...]

        ⚠️ 這個 function 會丟給 Worker thread 執行
        """
        return self.db_manager.get_ui_locations()
    
    def fetch_missions_from_db(self):
        """
        從 DB 取得 mission groups（背景執行）

        回傳：
        [(display_name, mir_code), ...]

        ⚠️ 這個 function 會丟給 Worker thread 執行
        """
        return self.db_manager.get_ui_missions()


    def get_room_error_from_db(self):
        return self.db_manager.get_room_error("MASTER")

    # ====== 開始任務 ======
    def on_create_task_db_clicked(self):
        start_data = self.cmb_start_point.currentData()
        end_data = self.cmb_end_point.currentData()
        # print("DEBUG start_data:", start_data)
        # print("DEBUG end_data:", end_data)
        if not start_data or not end_data:
            print("❌ 選單資料錯誤")
            return

        start_place = self.cmb_start_point.currentText()
        destination = self.cmb_end_point.currentText()
        print("DEBUG start_place:", start_place)
        print("DEBUG destination:", destination)

        # ⭐ 正確拆 data
        room_id = end_data["room_id"]
        mission_content = self.cmb_mission.currentText()

        # ⭐ 丟進 DB
        worker = DBWorker(
            create_new_db_task,
            self.db_manager,
            start_place,
            destination,
            mission_content,
            room_id
        )

        self.workers.append(worker)
        worker.finished.connect(self.on_task_success)
        worker.error.connect(self.on_task_error)
        worker.finished.connect(lambda: self._cleanup_worker(worker))
        worker.error.connect(lambda: self._cleanup_worker(worker))
        worker.start()
   

    def on_task_success(self, result):
        self.log(f"✅ 新增任務成功，DB ID: {result}")
        QMessageBox.information(self, "成功", f"新增任務成功，DB ID: {result}")

    def on_task_error(self, err):
        self.log(f"❌ 新增任務錯誤: {err}")
        QMessageBox.warning(self, "錯誤", err)


    # ===== 刪除任務 ======
    def on_delete_task_db_clicked(self):
        task_id_text = self.txt_delete_task_id.text().strip()

        if not task_id_text:
            QMessageBox.warning(self, "錯誤", "請輸入 task id")
            return
        try:
            task_id = int(task_id_text)
        except ValueError:
            QMessageBox.warning(self, "錯誤", "task id 必須是數字")
            return

        try:
            status = self.db_manager.get_task_status(task_id)
        except Exception as exc:
            QMessageBox.warning(self, "錯誤", f"無法讀取任務狀態：{exc}")
            return
        if status is None:
            QMessageBox.warning(self, "錯誤", f"找不到任務 {task_id}")
            return

        notify_ring_reset = should_request_ring_reset(status, self.env)
        if notify_ring_reset:
            answer = QMessageBox.question(
                self,
                "取消執行中任務",
                (
                    f"任務 {task_id} 已經在車上。\n"
                    f"取消後會請{self.env}中央台重置整台車，"
                    "其他還在排隊的任務會等重置完成再出發。\n"
                    "確定要取消嗎？"
                ),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
            try:
                self.db_manager.insert_reset_request(
                    task_id,
                    self.config.get("ROOM_ID"),
                )
            except Exception as exc:
                QMessageBox.warning(
                    self,
                    "錯誤",
                    f"無法通知{self.env}中央台，任務尚未取消。\n{exc}",
                )
                return

        try:
            self.db_manager.delete_task(task_id)
        except Exception as exc:
            QMessageBox.warning(self, "錯誤", f"任務刪除失敗：{exc}")
            return

        self.txt_delete_task_id.clear()
        if notify_ring_reset:
            self.log(f"🗑 任務 {task_id} 已刪除，已通知{self.env}中央台重置")
        else:
            self.log(f"🗑 任務 {task_id} 已刪除")

    # ====== log ======
    def log(self, text):
        from datetime import datetime

        now = datetime.now().strftime("%H:%M:%S")
        self.txt_log.append(f"[{now}] {text}")
    

    # ====== 每 n 秒查一次 ======
    def poll_room_status(self):
        """
        定時查詢 DB（非同步）

        流程：
        Timer → Worker → DB 查詢 → 回傳 → UI 更新

        ⭐ polling_busy：
        防止上一個還沒結束又啟動（避免 thread 疊加）
        """
        if self.polling_busy:
            return
        
        self.polling_busy = True

        # ===== DB polling =====
        worker = DBWorker(self.get_task_data)
        worker.finished.connect(self.handle_task_result)
        worker.error.connect(self.handle_task_error)
        self.workers.append(worker)
        worker.finished.connect(lambda: self._cleanup_poll_worker(worker))
        worker.error.connect(lambda: self._cleanup_poll_worker(worker))
        worker.start()

        # ===== API polling（新增 ⭐）=====

        worker_api = DBWorker(self.get_room_error_from_db)
        worker_api.finished.connect(self.update_api_light)
        worker_api.error.connect(self.handle_api_error)

        self.workers.append(worker_api)

        worker_api.finished.connect(lambda: self._cleanup_poll_worker(worker_api))
        worker_api.error.connect(lambda: self._cleanup_poll_worker(worker_api))

        worker_api.start()

        # ===== 房間心跳更新（新增 ⭐）=====
        worker_heartbeat = DBWorker(self.update_heartbeat)
        worker_heartbeat.finished.connect(self.handle_heartbeat_result)
        worker_heartbeat.error.connect(self.handle_heartbeat_error)

        self.workers.append(worker_heartbeat)

        worker_heartbeat.finished.connect(lambda: self._cleanup_poll_worker(worker_heartbeat))
        worker_heartbeat.error.connect(lambda: self._cleanup_poll_worker(worker_heartbeat))

        worker_heartbeat.start()

    def _cleanup_poll_worker(self, worker):
        """
        polling 專用 cleanup

        作用：
        - 移除 worker（避免記憶體累積）
        - 釋放 polling_busy（允許下一次執行）
        """
        if worker in self.workers:
            self.workers.remove(worker)
        self.polling_busy = False

    def _cleanup_worker(self, worker):
        if worker in self.workers:
            self.workers.remove(worker)    
    
    def handle_worker_error(self, err):
        self.log(f"⚠️ Worker 錯誤: {err}")

    def _set_status_light(self, label, is_ok, text):
        """
        Render status with an HTML colored dot to avoid emoji-font issues.
        """
        color = "#1FAE4B" if is_ok else "#D63A3A"
        label.setTextFormat(Qt.RichText)
        label.setText(f"<span style='color:{color};'>&#9679;</span> {text}")

    def get_task_data(self):
        room_id = self.config["ROOM_ID"]
        latest = self.db_manager.get_latest_task_for_room(room_id)
        queue = self.db_manager.get_active_task_queue()
        return {"latest": latest, "queue": queue}

    def _unpack_task_payload(self, payload):
        if isinstance(payload, dict) and "latest" in payload:
            return payload.get("latest"), payload.get("queue")
        return payload, None

    def _render_room_task_status(self, task, queue):
        self.lbl_room_task.setText(format_room_task_line(task, queue))

    def _render_pending_queue(self, queue):
        room_id = self.config.get("ROOM_ID")
        self.list_pending_tasks.clear()
        if not queue:
            item = QListWidgetItem("目前沒有待執行任務")
            item.setFlags(Qt.NoItemFlags)
            self.list_pending_tasks.addItem(item)
            return
        for index, row in enumerate(queue, start=1):
            item = QListWidgetItem(format_queue_item(row, index, room_id))
            item.setFlags(Qt.NoItemFlags)
            if str(row.get("room_id")) == str(room_id):
                item.setBackground(QColor("#1E70BF"))
                item.setForeground(QColor("white"))
            self.list_pending_tasks.addItem(item)

    # ====== 處理任務結果 ======
    def handle_task_result(self, payload):
        task, queue = self._unpack_task_payload(payload)
        self._render_room_task_status(task, queue)
        if queue is not None:
            self._render_pending_queue(queue)

        room_id = self.config["ROOM_ID"]
        # debug worker 數量狂疊加會當掉
        # self.log(f"目前 worker 數量: {len(self.workers)}")  # ⭐ 放這

        if self.db_error:
            self.log("✅ 資料庫連線已恢復")
            self.db_manager.clear_room_error(room_id)  # ⭐ 新增：清除異常狀態
            self.db_error = False

        self._set_status_light(self.lbl_status_v1, True, "資料庫連線正常")

        if not task:
            if not self.task_snapshot_initialized:
                self.task_snapshot_initialized = True
            if self.last_task_id is not None or self.last_status is not None:
                self.log(f"ℹ️ {room_id} 目前沒有任務")
                self.last_task_id = None
                self.last_status = None
            return

        current_task_id = task["id"]
        current_status = task["status"]

        if not self.task_snapshot_initialized:
            self.last_task_id = current_task_id
            self.last_status = current_status
            if current_status in ("Completed", "Aborted"):
                self.last_notified_task_id = current_task_id
            self.task_snapshot_initialized = True
            return

        if current_task_id != self.last_task_id or current_status != self.last_status:

            self.log(
                f"🔄 room_id={task['room_id']} | "
                f"id={task['id']} | "
                f"mq_id={task['mq_id']} | "
                f"status={task['status']} | "
                f"{task['start_point']} -> {task['target_point']} | "
                f"{task['mission_content']}"
            )

            self.last_task_id = current_task_id
            self.last_status = current_status

        if current_status == "Completed" and current_task_id != self.last_notified_task_id:
            self.show_notify("🚗 車輛到達", f"手術室 {room_id} 請卸貨")
            self.log(f"🔔 車已到達：{room_id}")

           
            if self.config["SOUND"]["ENABLE"]:
                winsound.Beep(
                    self.config["SOUND"]["FREQUENCY"],
                    self.config["SOUND"]["DURATION"]
                )

            self.last_notified_task_id = current_task_id

        if current_status == "Aborted" and current_task_id != self.last_notified_task_id:
            self.show_notify("⚠️ 任務中止", f"手術室 {room_id} 請聯絡控制室")
            self.log(f"⚠️ 任務中止：{room_id}")
            self.last_notified_task_id = current_task_id    
    
    
    def handle_task_error(self, err):
        if not self.db_error:
            self.log("⚠️ 資料庫連線異常，請確認網路")
            print("DB error:", err)
            self.db_manager.mark_room_error(self.config["ROOM_ID"], "DB_ERROR")  # ⭐ 新增
            self.db_error = True    
        self._set_status_light(self.lbl_status_v1, False, "資料庫連線異常")
        if hasattr(self, "lbl_room_task"):
            self.lbl_room_task.setText("本室任務：資料庫連線異常")
            self.list_pending_tasks.clear()
            item = QListWidgetItem("清單暫時無法更新")
            item.setFlags(Qt.NoItemFlags)
            self.list_pending_tasks.addItem(item)



    def update_api_light(self, status):
        if status == "API_ERROR":
            self._set_status_light(self.lbl_status_v2, False, "主控連線異常")
        else:
            self._set_status_light(self.lbl_status_v2, True, "主控連線正常")


    def handle_api_error(self, err):
        self.log("⚠️ DB查詢失敗")
        print("DB error:", err)
        self._set_status_light(self.lbl_status_v2, False, "主控連線異常")






    def update_heartbeat(self):
        """背景執行緒中運行的方法 - 更新房間心跳"""
        room_id = self.config["ROOM_ID"]
        self.db_manager.update_room_heartbeat(room_id)
        return f"✅ {room_id} 心跳已更新"

    def handle_heartbeat_result(self, result):
        """接收心跳更新結果 - 心跳成功表示 DB 正常，清除異常狀態"""
        # 如果有異常標記，清除它（因為心跳成功 = DB 連接正常）
        try:
            self.db_manager.clear_room_error(self.config["ROOM_ID"])
        except:
            pass  # 忽略清除失敗，不影響心跳

    def handle_heartbeat_error(self, err):
        """處理心跳更新錯誤"""
        self.log(f"❌ 心跳更新失敗: {err}")

    # 檢查 host 是否合法
    def is_valid_host(self, host):
        import socket

        try:
            socket.gethostbyname(host)
            return True
        except:
            return False

    # ===== 環境切換 =====
    # 功能：
    # - 載入 config（INNER / OUTER）
    # - 切換 DB 連線（不同主控）
    # - 重新啟動 polling timer
    # - 重新載入 map / mission（目前仍用 API）
    def on_env_changed(self, text):

        # ⭐ 先防呆（避免 KeyError）
        if text not in self.CONFIG_MAP:
            QMessageBox.critical(self, "錯誤", f"未知環境: {text}")
            return

        # 判斷是不是 exe
        if getattr(sys, 'frozen', False):
            # ✅ exe模式 → 用 exe 的資料夾
            BASE_DIR = os.path.dirname(sys.executable)
        else:
            # ✅ 開發模式 → 用原始程式資料夾
            BASE_DIR = os.path.dirname(os.path.abspath(__file__))

        CONFIG_DIR = "configs"
            
        config_path = os.path.join(BASE_DIR,CONFIG_DIR, self.CONFIG_MAP[text])

         # ⭐ 檔案存在檢查
        if not os.path.exists(config_path):
            QMessageBox.critical(self, "錯誤", f"找不到設定檔: {config_path}")
            return

        with open(config_path, "r", encoding="utf-8") as f:
            self.config = json.load(f)
        functions.MIR_IP = self.config.get("MIR_IP") or functions.MIR_IP
        self._vehicle_generation += 1
        self._vehicle_ok = None
        self._vehicle_link_state = None
        if hasattr(self, "lbl_room_task"):
            self.lbl_room_task.setText("本室任務：查詢中")
            self.list_pending_tasks.clear()
            self.lbl_vehicle_status.setText("全車狀態：查詢中")
            self.lbl_vehicle_light.setText("車子連線查詢中")
        self._start_vehicle_poll()
        self.apply_room_display_text()
        self.last_task_id = None
        self.last_status = None
        self.last_notified_task_id = None
        self.task_snapshot_initialized = False

        self.env = text   # ⭐ 很重要（給下面用）

        # ⭐ 切換前清掉舊 DB（建議）
        if hasattr(self, "db_manager"):
            try:
                self.db_manager.close()
            except:
                pass

        self.db_manager = TaskDBManager(self.config["DB_CONFIG"])
        if not self.db_manager.connect():
            QMessageBox.critical(self, "錯誤", "無法連線到 PostgreSQL，請檢查 DB_CONFIG。")
            return

        print(f"切換到 {text}")
        # print("MIR_IP:", self.config["MIR_IP"])
        # print("SOUND:", self.config["SOUND"]["FREQUENCY"])

         # ⭐ 第一次不顯示
        if not self.is_first_load:
            QMessageBox.information(self, "環境切換", f"已切換到 {text}")

        self.is_first_load = False

        # ⭐ 加這行（切換時檢查）
        self.check_env_safety()
        worker_map = DBWorker(self.fetch_locations_from_db)
        worker_map.finished.connect(self.load_map_positions_from_db)
        self.workers.append(worker_map)
        worker_map.finished.connect(lambda: self._cleanup_worker(worker_map))
        worker_map.error.connect(lambda: self._cleanup_worker(worker_map))
        
        worker_map.start()

        worker_mission = DBWorker(self.fetch_missions_from_db)
        worker_mission.finished.connect(self.load_mission_groups_from_db)
        self.workers.append(worker_mission)
        worker_mission.finished.connect(lambda: self._cleanup_worker(worker_mission))
        worker_mission.error.connect(lambda: self._cleanup_worker(worker_mission))
        worker_mission.start()
        # 避免舊 timer 還在跑 + 新 timer 再跑 ❌
        self.poll_timer.stop()
        # 開始新的 timer
        self.poll_timer.start(self.config["POLL_INTERVAL"])

    def _start_vehicle_poll(self):
        if not hasattr(self, "vehicle_timer"):
            self.vehicle_timer = QTimer(self)
            self.vehicle_timer.setInterval(VEHICLE_POLL_MS)
            self.vehicle_timer.timeout.connect(self.schedule_vehicle_status_refresh)
        self.vehicle_timer.start()
        QTimer.singleShot(200, self.schedule_vehicle_status_refresh)

    def schedule_vehicle_status_refresh(self):
        if self.vehicle_poll_busy or not getattr(self, "db_manager", None):
            return
        self.vehicle_poll_busy = True
        generation = self._vehicle_generation
        worker = DBWorker(self.db_manager.get_vehicle_status_snapshot)
        self._vehicle_worker = worker
        self.workers.append(worker)
        worker.finished.connect(lambda result, g=generation: self._apply_vehicle_report(result, g))
        worker.error.connect(lambda _err, g=generation: self._apply_vehicle_unavailable(g))
        worker.finished.connect(lambda: self._cleanup_vehicle_worker(worker))
        worker.error.connect(lambda: self._cleanup_vehicle_worker(worker))
        worker.start()

    def _cleanup_vehicle_worker(self, worker):
        if worker in self.workers:
            self.workers.remove(worker)
        if getattr(self, "_vehicle_worker", None) is worker:
            self._vehicle_worker = None
            self.vehicle_poll_busy = False

    def _apply_vehicle_report(self, report, generation=None):
        if generation is not None and generation != self._vehicle_generation:
            return
        if not isinstance(report, dict) or not report.get("fresh"):
            self._apply_vehicle_unavailable(generation)
            return
        if not report.get("connected"):
            self._apply_vehicle_offline(generation)
            return
        self._remember_vehicle_link("ok")
        self.lbl_vehicle_status.setText(
            format_vehicle_status_line(report.get("state_text"), report.get("mission_text"))
        )
        self._set_status_light(self.lbl_vehicle_light, True, "車子連線正常")

    def _apply_vehicle_offline(self, generation=None):
        if generation is not None and generation != self._vehicle_generation:
            return
        self._remember_vehicle_link("offline")
        self.lbl_vehicle_status.setText("全車狀態：連線中斷")
        self._set_status_light(self.lbl_vehicle_light, False, "車子連線異常")

    def _apply_vehicle_unavailable(self, generation=None):
        if generation is not None and generation != self._vehicle_generation:
            return
        self._remember_vehicle_link("unavailable")
        self.lbl_vehicle_status.setText("全車狀態：無法取得")
        self._set_status_light(self.lbl_vehicle_light, False, "中央台未回報")

    def _remember_vehicle_link(self, state):
        previous = getattr(self, "_vehicle_link_state", None)
        if previous != state:
            if state == "ok" and previous in ("offline", "unavailable"):
                self.log("車子連線已恢復")
            elif state == "offline" and previous != "offline":
                self.log("車子連線中斷")
            elif state == "unavailable" and previous is not None:
                self.log("尚未取得中央台的車子狀態")
            self._vehicle_link_state = state
        self._vehicle_ok = state == "ok"


    # 寫內外環防呆 function 
    def check_env_safety(self):
        db_host = self.config["DB_CONFIG"]["host"]   # ⭐ 改這裡

        if not self.is_valid_host(db_host):
            QMessageBox.critical(None, "錯誤", f"❌ DB host 格式錯誤: {db_host}")
            return False

        if db_host in ["localhost", "127.0.0.1"]:
            print("⚠️ Local DB，跳過環境檢查")
            return True

        # 取得環境對應的 DB host
        expected_map = self.config.get("EXPECTED_DB_HOST", {})
         # ENV 告訴你「現在是哪個環境」，ENV 告訴你「現在是哪個環境」
        expected_host = expected_map.get(self.config.get("ENV"))

        if expected_host and db_host != expected_host:
            QMessageBox.critical(
                None,
                "錯誤",
                f"❌ {self.env} 環境 DB 設定錯誤\n目前: {db_host}\n應該: {expected_host}"
            )
            return False

        return True


    # 開機檢查
    def startup_check(self):

        if getattr(sys, 'frozen', False):
            BASE_DIR = os.path.dirname(sys.executable)
        else:
            BASE_DIR = os.path.dirname(os.path.abspath(__file__))

        CONFIG_DIR = os.path.join(BASE_DIR, "configs")

        if not os.path.exists(CONFIG_DIR):
            QMessageBox.critical(self, "錯誤", "❌ 找不到 configs 資料夾")
            sys.exit()

        if not os.listdir(CONFIG_DIR):
            QMessageBox.critical(self, "錯誤", "❌ 沒有任何 config 檔案")
            sys.exit()




    # 載入地圖位置與任務
    def init_data(self):

        """
        初始化資料（非同步）

        流程：
        Thread → 呼叫 API → 回傳資料 → 主執行緒更新 UI

        ⚠️ 不能直接呼叫 load_map_positions()
        因為裡面有 UI 操作
        """

        # ===== 地圖（改為從 DB 讀取）=====
        worker_map = DBWorker(self.fetch_locations_from_db)

        # DB → UI（ComboBox）
        worker_map.finished.connect(self.load_map_positions_from_db)

        # 錯誤處理
        worker_map.error.connect(self.handle_worker_error)

        # 管理 thread（避免被 GC 回收）
        self.workers.append(worker_map)

        # thread 結束後清理
        worker_map.finished.connect(lambda: self._cleanup_worker(worker_map))
        worker_map.error.connect(lambda: self._cleanup_worker(worker_map))

        # 啟動背景執行
        worker_map.start()

        worker_mission = DBWorker(self.fetch_missions_from_db)
        worker_mission.finished.connect(self.load_mission_groups_from_db)
        worker_mission.error.connect(self.handle_worker_error)

        self.workers.append(worker_mission)
        worker_mission.finished.connect(lambda: self._cleanup_worker(worker_mission))
        worker_mission.error.connect(lambda: self._cleanup_worker(worker_mission))

        worker_mission.start()

_SINGLE_INSTANCE_HANDLE = None
OPERATING_ROOM_INSTANCE_MUTEX = r"Local\AMR_Task_System_OperatingRoom"


def acquire_single_instance(mutex_name):
    """佔住這支程式的鎖。已經有同一支在跑時回傳 False。"""
    global _SINGLE_INSTANCE_HANDLE
    if sys.platform != "win32":
        return True
    import ctypes
    from ctypes import wintypes

    ERROR_ALREADY_EXISTS = 183
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.CreateMutexW(None, False, mutex_name)
    if not handle:
        return True
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False
    _SINGLE_INSTANCE_HANDLE = handle
    return True


def refuse_duplicate_instance(message):
    """第二個程式只用 Windows 訊息框提示，不建立 Qt，避免結束時把已開啟的視窗卡死。"""
    import ctypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.MessageBoxW.argtypes = (
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_uint,
    )
    user32.MessageBoxW.restype = ctypes.c_int
    mb_ok = 0x00000000
    mb_iconwarning = 0x00000030
    mb_setforeground = 0x00010000
    mb_topmost = 0x00040000
    user32.MessageBoxW(
        None,
        message,
        "程式已在執行中",
        mb_ok | mb_iconwarning | mb_setforeground | mb_topmost,
    )
    os._exit(0)


if __name__ == "__main__":

    import sys

    if not acquire_single_instance(OPERATING_ROOM_INSTANCE_MUTEX):
        refuse_duplicate_instance("手術室軟體已經在執行，請勿重複開啟。")

    app = QApplication(sys.argv)
    # message box title 也能是深色
    app.setStyle("Fusion")
    
    app.setStyleSheet("""
    QWidget {
        background-color: rgb(0,0,0);
        color: white;
    }

    QMessageBox {
        color: white;
    }
    """)
    window = MainWindow()
    window.show()

    sys.exit(app.exec())
