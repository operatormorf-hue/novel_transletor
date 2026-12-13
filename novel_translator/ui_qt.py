"""Qt 6 by default; use a distro's already-installed Qt 5 / PySide2 if necessary."""
try:
    from PySide6 import QtCore, QtGui, QtWidgets
    QShortcut = QtGui.QShortcut
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    from PySide2 import QtCore, QtGui, QtWidgets
    QShortcut = QtWidgets.QShortcut

Qt = QtCore.Qt
QThread = QtCore.QThread
QTimer = QtCore.QTimer
QItemSelectionModel = QtCore.QItemSelectionModel
QKeySequence = QtGui.QKeySequence
QAbstractItemView = QtWidgets.QAbstractItemView
QApplication = QtWidgets.QApplication
QCheckBox = QtWidgets.QCheckBox
QComboBox = QtWidgets.QComboBox
QDialog = QtWidgets.QDialog
QDialogButtonBox = QtWidgets.QDialogButtonBox
QFileDialog = QtWidgets.QFileDialog
QFormLayout = QtWidgets.QFormLayout
QHeaderView = QtWidgets.QHeaderView
QHBoxLayout = QtWidgets.QHBoxLayout
QInputDialog = QtWidgets.QInputDialog
QLabel = QtWidgets.QLabel
QLineEdit = QtWidgets.QLineEdit
QMainWindow = QtWidgets.QMainWindow
QMessageBox = QtWidgets.QMessageBox
QPlainTextEdit = QtWidgets.QPlainTextEdit
QProgressBar = QtWidgets.QProgressBar
QPushButton = QtWidgets.QPushButton
QSpinBox = QtWidgets.QSpinBox
QSplitter = QtWidgets.QSplitter
QStackedWidget = QtWidgets.QStackedWidget
QTabWidget = QtWidgets.QTabWidget
QTableWidget = QtWidgets.QTableWidget
QTableWidgetItem = QtWidgets.QTableWidgetItem
QVBoxLayout = QtWidgets.QVBoxLayout
QWidget = QtWidgets.QWidget


def execute(obj):
    return obj.exec() if hasattr(obj, "exec") else obj.exec_()
