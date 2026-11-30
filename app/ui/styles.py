QSS_STYLE = """
QMainWindow {
    background-color: #09090B;
}
QWidget {
    font-family: 'Segoe UI', sans-serif;
    color: #F3F4F6;
}
#SidebarWidget {
    background-color: #121214;
    border-right: 1px solid #27272A;
}
#SidebarTitle {
    font-size: 18px;
    font-weight: bold;
    color: #84CC16;
}
#HeaderTitle {
    font-size: 16px;
    font-weight: bold;
    color: #F3F4F6;
}
QPushButton[class="nav-btn"] {
    background-color: transparent;
    color: #9CA3AF;
    text-align: left;
    padding: 10px 14px;
    border-radius: 6px;
    font-size: 13px;
    font-weight: 500;
    border: none;
}
QPushButton[class="nav-btn"]:hover {
    background-color: #1F1F23;
    color: #F3F4F6;
}
QPushButton[class="nav-btn"]:checked {
    background-color: #1F2937;
    color: #84CC16;
    font-weight: bold;
}
QPushButton[class="primary-btn"] {
    background-color: #84CC16;
    color: #09090B;
    font-weight: bold;
    padding: 10px 18px;
    border-radius: 6px;
    border: none;
}
QPushButton[class="primary-btn"]:hover {
    background-color: #A3E635;
}
QPushButton[class="secondary-btn"] {
    background-color: #27272A;
    color: #F3F4F6;
    font-weight: 500;
    padding: 10px 18px;
    border-radius: 6px;
    border: 1px solid #3F3F46;
}
QPushButton[class="secondary-btn"]:hover {
    background-color: #3F3F46;
}
QFrame[class="card-widget"] {
    background-color: #121214;
    border: 1px solid #27272A;
    border-radius: 8px;
    padding: 16px;
}
QScrollBar:vertical {
    background: #121214;
    width: 12px;
    margin: 0;
    border-radius: 6px;
}
QScrollBar::handle:vertical {
    background: #3F3F46;
    min-height: 30px;
    border-radius: 6px;
}
QScrollBar::handle:vertical:hover {
    background: #52525B;
}
QScrollBar:horizontal {
    background: #121214;
    height: 12px;
    margin: 0;
    border-radius: 6px;
}
QScrollBar::handle:horizontal {
    background: #3F3F46;
    min-width: 30px;
    border-radius: 6px;
}
QScrollBar::handle:horizontal:hover {
    background: #52525B;
}
QScrollBar::add-line, QScrollBar::sub-line {
    height: 0px;
    width: 0px;
}
QScrollBar::add-page, QScrollBar::sub-page {
    background: transparent;
}
"""
