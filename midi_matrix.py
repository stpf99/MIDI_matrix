#!/usr/bin/env python3
"""
MIDI Matrix Manager - Final (Config Support)
Zarządza wieloma instancjami rtpmidid i połączeniami MIDI.
Obsługuje zapis/odczyt konfiguracji do pliku JSON.
"""

import sys
import mido
import threading
import time
import subprocess
import json
import os
from typing import Optional, List, Dict

# GUI
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, 
    QLabel, QPushButton, QTextEdit, QGroupBox, QComboBox, QMessageBox, 
    QTableWidget, QTableWidgetItem, QHeaderView, QInputDialog, QDialog, 
    QLineEdit, QFormLayout, QDialogButtonBox, QFileDialog
)
from PyQt6.QtCore import Qt, pyqtSignal, QObject, QThread
from PyQt6.QtGui import QFont, QColor

# --- Stałe ---
CONFIG_FILE = "midi_matrix_config.json"

# --- Logika ---

class BridgeLogSignal(QObject):
    log = pyqtSignal(str, str)
    ports_updated = pyqtSignal(list, list)

class RtpMidiInstance:
    """Reprezentuje pojedynczą instancję demona rtpmidid"""
    def __init__(self, name: str, port: str, log_signal):
        self.name = name
        self.port = port
        self.log_signal = log_signal
        self.process: Optional[subprocess.Popen] = None
        self.running = False

    def start(self):
        if self.running: return True
        try:
            subprocess.run(["which", "rtpmidid"], check=True, capture_output=True)
            cmd = ["rtpmidid", "--name", self.name, "--port", self.port]
            self.log_signal.log.emit(f"🚀 Start instancji '{self.name}' na porcie {self.port}...", "blue")
            self.process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.running = True
            return True
        except subprocess.CalledProcessError:
            self.log_signal.log.emit(f"❌ BŁĄD: Brak 'rtpmidid'.", "red")
            return False
        except Exception as e:
            self.log_signal.log.emit(f"❌ Błąd startu {self.name}: {e}", "red")
            return False

    def stop(self):
        if self.process:
            try:
                self.process.terminate()
                self.process.wait(timeout=2)
                self.log_signal.log.emit(f"🛑 Zatrzymano instancję '{self.name}'", "orange")
            except:
                self.process.kill()
            self.process = None
        self.running = False

class ConnectionWorker(QThread):
    """Wątek obsługujący pojedyncze połączenie MIDI (In -> Out)"""
    def __init__(self, in_port_name, out_port_name, log_signal):
        super().__init__()
        self.in_port_name = in_port_name
        self.out_port_name = out_port_name
        self.log_signal = log_signal
        self.running = False

    def run(self):
        self.running = True
        try:
            with mido.open_input(self.in_port_name) as inport:
                with mido.open_output(self.out_port_name) as outport:
                    self.log_signal.log.emit(f"🔗 Połączono {self.in_port_name} -> {self.out_port_name}", "green")
                    while self.running:
                        msg = inport.receive(block=False)
                        if msg is not None:
                            outport.send(msg)
                            if msg.type in ['note_on', 'note_off']:
                                if msg.type == 'note_on' and msg.velocity > 0:
                                    self.log_signal.log.emit(f"🎹 [{self.in_port_name}] Note ON {msg.note}", "blue")
                        time.sleep(0.001)
        except Exception as e:
            if self.running: 
                self.log_signal.log.emit(f"❌ Błąd mostu ({self.in_port_name}): {e}", "red")
                self.running = False # Zatrzymaj jeśli wystąpił błąd
        finally:
            # Logujemy tylko jeśli to był planowany stop lub błąd krytyczny
            pass

    def stop(self):
        self.running = False
        self.wait()

class PortScanner(QThread):
    """Skanuje porty ALSA"""
    def __init__(self, log_signal: BridgeLogSignal):
        super().__init__()
        self.log_signal = log_signal
        self.running = False

    def run(self):
        self.running = True
        while self.running:
            try:
                all_inputs = mido.get_input_names()
                all_outputs = mido.get_output_names()
                
                keywords_network = ["Network", "RTP", "iPad"]
                
                local_ports = []
                network_ports = []

                for port in all_inputs:
                    is_network = any(kw.lower() in port.lower() for kw in keywords_network)
                    if "Midi Through" not in port:
                        if is_network:
                            network_ports.append(port)
                        else:
                            local_ports.append(port)
                
                target_ports = []
                for port in all_outputs:
                    if "Midi Through" not in port and port not in local_ports: 
                        if any(kw.lower() in port.lower() for kw in keywords_network):
                             target_ports.append(port)

                self.log_signal.ports_updated.emit(local_ports, target_ports)
                time.sleep(2)
            except Exception as e:
                time.sleep(2)

    def stop(self):
        self.running = False

# --- Dialog dodawania serwera ---

class AddServerDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Dodaj Serwer Sieciowy")
        self.layout = QFormLayout(self)
        
        self.name_input = QLineEdit("LinuxBridge")
        self.port_input = QLineEdit("5004")
        self.port_input.setPlaceholderText("np. 5004, 5006")
        
        self.layout.addRow("Nazwa Sesji (iOS):", self.name_input)
        self.layout.addRow("Port UDP:", self.port_input)
        
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.layout.addRow(self.buttons)

    def get_data(self):
        return self.name_input.text(), self.port_input.text()

# --- GUI ---

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("MIDI Matrix Manager (Final + Config)")
        self.resize(1000, 800)
        
        self.log_signal = BridgeLogSignal()
        self.log_signal.log.connect(self.append_log)
        self.log_signal.ports_updated.connect(self.update_port_lists)

        self.instances: Dict[str, RtpMidiInstance] = {}
        self.scanner = PortScanner(self.log_signal)
        self.active_connections: Dict[str, ConnectionWorker] = {}

        self.init_ui()
        self.scanner.start()
        self.load_config() # Auto-load przy starcie

    def init_ui(self):
        main_widget = QWidget()
        self.setCentralWidget(main_widget)
        layout = QVBoxLayout(main_widget)

        # --- Przyciski Systemowe (Config) ---
        top_bar = QHBoxLayout()
        btn_save = QPushButton("💾 Zapisz Konfigurację")
        btn_save.clicked.connect(self.save_config)
        btn_save.setStyleSheet("QPushButton { background-color: #FF9800; color: white; font-weight: bold; }")
        top_bar.addWidget(btn_save)
        
        lbl_hint = QLabel("Konfiguracja zapisywana do 'midi_matrix_config.json'")
        lbl_hint.setStyleSheet("color: gray; font-style: italic;")
        top_bar.addWidget(lbl_hint)
        top_bar.addStretch()
        layout.addLayout(top_bar)

        # --- Sekcja 1: Serwery ---
        grp_servers = QGroupBox("🌐 Serwery Sieciowe (rtpmidid instances)")
        layout_servers = QVBoxLayout()
        
        self.table_servers = QTableWidget()
        self.table_servers.setColumnCount(3)
        self.table_servers.setHorizontalHeaderLabels(["Nazwa (iOS)", "Port", "Akcja"])
        self.table_servers.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table_servers.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table_servers.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table_servers.setMaximumHeight(120)
        layout_servers.addWidget(self.table_servers)
        
        layout_servers_btns = QHBoxLayout()
        btn_add_server = QPushButton("➕ Dodaj Serwer")
        btn_add_server.clicked.connect(self.add_server_dialog)
        layout_servers_btns.addWidget(btn_add_server)
        layout_servers_btns.addStretch()
        layout_servers.addLayout(layout_servers_btns)
        
        grp_servers.setLayout(layout_servers)
        layout.addWidget(grp_servers)

        # --- Sekcja 2: Matrix ---
        grp_matrix = QGroupBox("🔗 Mosty MIDI (Local -> Network)")
        layout_matrix = QHBoxLayout()

        col_src = QVBoxLayout()
        col_src.addWidget(QLabel("<b>Źródło (Local Input):</b>"))
        self.combo_src = QComboBox()
        col_src.addWidget(self.combo_src)
        layout_matrix.addLayout(col_src)

        layout_matrix.addWidget(QLabel("➡️", font=QFont("Arial", 20)))

        col_dst = QVBoxLayout()
        col_dst.addWidget(QLabel("<b>Cel (Network Output):</b>"))
        self.combo_dst = QComboBox()
        col_dst.addWidget(self.combo_dst)
        layout_matrix.addLayout(col_dst)

        col_btn = QVBoxLayout()
        col_btn.addStretch()
        self.btn_connect = QPushButton("➕ POŁĄCZ")
        self.btn_connect.setEnabled(False)
        self.btn_connect.setStyleSheet("QPushButton { background-color: #2196F3; color: white; font-weight: bold; padding: 8px; }")
        self.btn_connect.clicked.connect(self.add_connection_from_ui)
        col_btn.addWidget(self.btn_connect)
        col_btn.addStretch()
        layout_matrix.addLayout(col_btn)

        grp_matrix.setLayout(layout_matrix)
        layout.addWidget(grp_matrix)

        # --- Sekcja 3: Aktywne Mosty ---
        grp_active = QGroupBox("⚡ Aktywne Mosty")
        layout_active = QVBoxLayout()
        self.table_active = QTableWidget()
        self.table_active.setColumnCount(4)
        self.table_active.setHorizontalHeaderLabels(["ID", "Źródło", "Cel", "Akcja"])
        self.table_active.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table_active.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        layout_active.addWidget(self.table_active)
        grp_active.setLayout(layout_active)
        layout.addWidget(grp_active, 2)

        # --- Logi ---
        grp_log = QGroupBox("📋 Dziennik")
        layout_log = QVBoxLayout()
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont("Courier New", 9))
        layout_log.addWidget(self.log_text)
        grp_log.setLayout(layout_log)
        layout.addWidget(grp_log, 1)

    # --- Logika Serwerów ---

    def add_server_dialog(self):
        dialog = AddServerDialog(self)
        if dialog.exec():
            name, port = dialog.get_data()
            if not name or not port: return
            if name in self.instances:
                QMessageBox.warning(self, "Błąd", "Serwer o tej nazwie już istnieje!")
                return
            self.add_server_internal(name, port)

    def add_server_internal(self, name: str, port: str):
        """Dodaje serwer i uruchamia go (dla użycia z GUI lub Configu)"""
        inst = RtpMidiInstance(name, port, self.log_signal)
        inst.start()
        self.instances[name] = inst
        
        row = self.table_servers.rowCount()
        self.table_servers.insertRow(row)
        self.table_servers.setItem(row, 0, QTableWidgetItem(name))
        self.table_servers.setItem(row, 1, QTableWidgetItem(port))
        
        btn_stop = QPushButton("🛑 Stop")
        btn_stop.clicked.connect(lambda ch, r=row, n=name: self.remove_server(r, n))
        self.table_servers.setCellWidget(row, 2, btn_stop)
        
        self.log(f"✅ Dodano serwer: {name}:{port}", "green")

    def remove_server(self, row, name):
        if name in self.instances:
            self.instances[name].stop()
            del self.instances[name]
        self.table_servers.removeRow(row)

    # --- Logika Połączeń ---

    def add_connection_from_ui(self):
        """Wywoływane przez przycisk 'Połącz'"""
        src = self.combo_src.currentText()
        dst = self.combo_dst.currentText()
        
        if not src or not dst or "Uruchom" in dst or "Brak" in dst:
            QMessageBox.warning(self, "Błąd", "Wybierz poprawne porty!")
            return
        
        self.add_connection_internal(src, dst)

    def add_connection_internal(self, src_name: str, dst_name: str):
        """Dodaje wiersz i próbuje uruchomić worker (dla GUI lub Configu)"""
        conn_id = f"{src_name.split()[-1]}->{dst_name.split()[-1]}"
        if conn_id in self.active_connections:
            # Jeśli już istnieje, ignorujemy lub aktualizujemy
            return

        row = self.table_active.rowCount()
        self.table_active.insertRow(row)
        self.table_active.setItem(row, 0, QTableWidgetItem(conn_id))
        self.table_active.setItem(row, 1, QTableWidgetItem(src_name))
        self.table_active.setItem(row, 2, QTableWidgetItem(dst_name))
        
        btn_del = QPushButton("❌ Usuń")
        btn_del.clicked.connect(lambda ch, r=row, c_id=conn_id: self.remove_connection(r, c_id))
        self.table_active.setCellWidget(row, 3, btn_del)

        # Próba połączenia
        try:
            worker = ConnectionWorker(src_name, dst_name, self.log_signal)
            worker.start()
            self.active_connections[conn_id] = worker
            # Log jest emitowany wewnątrz workera
        except Exception as e:
            self.log(f"⚠️ Nie udało się uruchomić mostu {conn_id}: {e}", "orange")

    def remove_connection(self, row, conn_id):
        if conn_id in self.active_connections:
            self.active_connections.pop(conn_id).stop()
        self.table_active.removeRow(row)

    # --- Konfiguracja ---

    def save_config(self):
        data = {
            "servers": [
                {"name": inst.name, "port": inst.port} 
                for inst in self.instances.values()
            ],
            "connections": [
                {"src": worker.in_port_name, "dst": worker.out_port_name} 
                for worker in self.active_connections.values()
            ]
        }
        
        try:
            with open(CONFIG_FILE, "w") as f:
                json.dump(data, f, indent=4)
            self.log(f"💾 Konfiguracja zapisana do {CONFIG_FILE}", "green")
            QMessageBox.information(self, "Sukces", "Konfiguracja zapisana!")
        except Exception as e:
            QMessageBox.critical(self, "Błąd", f"Nie udało się zapisać: {e}")

    def load_config(self):
        if not os.path.exists(CONFIG_FILE):
            self.log(f"ℹ️ Brak pliku konfiguracyjnego {CONFIG_FILE}. Rozpoczynam pustą sesję.", "gray")
            return

        try:
            with open(CONFIG_FILE, "r") as f:
                data = json.load(f)

            self.log(f"📂 Wczytywanie konfiguracji...", "blue")

            # Wczytaj serwery
            for srv in data.get("servers", []):
                if srv["name"] not in self.instances:
                    self.add_server_internal(srv["name"], srv["port"])
            
            # Wczytaj połączenia
            # Dajemy chwilę czasu na odświeżenie portów, ale nie jesteśmy w pętli eventów tutaj.
            # Po prostu dodajemy wiersze. Workery same spróbują się połączyć.
            # Jeśli portów nie ma jeszcze w systemie (np. iPad nie podłączony), worker może wyjść,
            # ale wiersz zostanie w tabeli jako przypomnienie co chciało się połączyć.
            
            # Opóźnienie drobne żeby porty sieciowe zdążyły się pojawić po starcie daemonów
            time.sleep(1) 

            for conn in data.get("connections", []):
                self.add_connection_internal(conn["src"], conn["dst"])
            
            self.log("✅ Konfiguracja wczytana.", "green")

        except Exception as e:
            self.log(f"❌ Błąd wczytywania konfiguracji: {e}", "red")

    # --- Aktualizacje UI ---

    def update_port_lists(self, local: List[str], network: List[str]):
        # Źródła
        curr_src = self.combo_src.currentText()
        self.combo_src.clear()
        self.combo_src.addItems(local)
        if curr_src in local:
            self.combo_src.setCurrentText(curr_src)
        
        # Cele
        curr_dst = self.combo_dst.currentText()
        self.combo_dst.clear()
        if not network:
            self.combo_dst.addItem("(Uruchom serwer i połącz iOS)")
        else:
            self.combo_dst.addItems(network)
            if curr_dst in network:
                self.combo_dst.setCurrentText(curr_dst)
        
        self.btn_connect.setEnabled(len(local) > 0 and len(network) > 0)

    def append_log(self, text: str, color: str):
        color_map = {"black": "#000", "red": "#D32F2F", "green": "#388E3C", "blue": "#1976D2", "orange": "#F57C00"}
        self.log_text.setTextColor(QColor(color_map.get(color, "black")))
        self.log_text.append(text)
        sb = self.log_text.verticalScrollBar()
        sb.setValue(sb.maximum())

    def log(self, text, color):
        timestamp = time.strftime("%H:%M:%S")
        self.log_signal.log.emit(f"[{timestamp}] {text}", color)

    def closeEvent(self, event):
        self.save_config() # Auto-save przy wyjściu
        self.scanner.stop()
        for name, inst in self.instances.items():
            inst.stop()
        for conn_id, worker in self.active_connections.items():
            worker.stop()
        event.accept()

if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())