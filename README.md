# 📄 InstaFile - Intelligent Document Classifier with Local AI

**InstaFile** is a modern, high-performance application that automates the processing, classification, and renaming of scanned documents and images using local Artificial Intelligence and advanced OCR.

Designed to run privately and locally, InstaFile monitors an input directory, instantly detects new files (PDF, PNG, JPG), extracts their text content, and utilizes local Large Language Models (LLMs) via **Ollama** to systematically rename and archive them into organized folders based on their content categories.

---

## 📸 Screenshots & Preview

<p align="center">
  <img src="docs/images/dashboard.png" width="85%" alt="InstaFile Dashboard Preview" />
</p>

<p align="center">
  <img src="docs/images/downloads.png" width="42%" alt="Downloads Tab" />
  &nbsp;&nbsp;
  <img src="docs/images/settings.png" width="42%" alt="Settings Tab" />
</p>

---

## ✨ Key Features

- 🕵️‍♂️ **Real-Time Folder Watcher**: Automatically monitors your inbox directory (`buzon_entrada`), processing new documents the moment they arrive.
- 🔍 **Multi-Format OCR**: Extracts text from images (`pytesseract`) and PDFs (`pypdf` / `pdf2image`), even from low-resolution or scanned files.
- 🧠 **Semantic Classification with Local AI**: Classifies, categorizes, and generates smart filename suggestions based on the actual content of the document using local LLMs (defaults to `llama3` via Ollama).
- 💻 **Premium Web Interface**: An intuitive dashboard featuring file processing history with context menus, system configuration, and an integrated AI model download manager.
- 🔒 **100% Private and Secure**: By running OCR processing and Ollama locally, your confidential documents never leave your machine.
- ⚙️ **Simple Configuration**: Manage input/output paths, active AI models, and notification alerts directly from the settings panel.

---

## 🛠️ Prerequisites

Before running InstaFile, make sure you have the following installed on your system:

1. **Python 3.10 or higher** (Ensure "Add Python to PATH" is checked during installation).
2. **Tesseract OCR**: 
   - Required for extracting text from image files.
   - **Windows**: Download the installer from [UB-Mannheim](https://github.com/UB-Mannheim/tesseract/wiki) and add it to your system PATH.
   - **Linux**: `sudo apt install tesseract-ocr`
   - **macOS**: `brew install tesseract`
3. **Poppler** (Required to convert PDF pages into images for OCR processing):
   - **Windows**: Download poppler for Windows and add the `bin/` folder to your system PATH.
   - **Linux**: `sudo apt install poppler-utils`
   - **macOS**: `brew install poppler`
4. **Ollama (Local AI Engine)**:
   - **On Windows**: The application will **automatically download, extract, and launch** a portable version of Ollama inside the `bundled_ollama/` folder upon first run. No manual setup is needed.
   - **On macOS/Linux or Custom setups**: Install [Ollama](https://ollama.com/) globally and make sure the service is running.
   - **AI Models**: You can search, download, and manage models (such as `llama3`, `mistral`, etc.) directly from the **Downloads** tab in the web interface.

---

## 🚀 Installation & Setup

Follow these steps to get the project up and running locally:

### 1. Clone the repository
```bash
git clone https://github.com/your-username/InstaFile.git
cd InstaFile
```

### 2. Create & activate a virtual environment (Recommended)
On Windows:
```bash
python -m venv venv
venv\Scripts\activate
```
On macOS/Linux:
```bash
python3 -m venv venv
source venv/bin/activate
```

### 3. Install Python dependencies
```bash
pip install -r requirements.txt
```

### 4. Initial Configuration
Copy the template configuration file:
```bash
copy config.json.example config.json
```
*Note: The application will automatically generate this file along with all required folders (`buzon_entrada`, `escaneos_salida`, `logs`, etc.) on its first launch if they don't exist.*

---

## 💻 Execution

To launch the InstaFile server and open the web dashboard:

1. Run the main server script:
   ```bash
   python server.py
   ```
2. Open your web browser and navigate to:
   [http://localhost:8000](http://localhost:8000)

Alternatively, on Windows, you can launch the app by double-clicking the helper script `Iniciar_InstaFiles.bat`.

---

## 📁 Repository Structure

Below is a simplified layout of the source files included in this repository:

```
InstaFile/
│
├── static/                  # Web Frontend (HTML, CSS, and JS)
│   └── index.html           # Main user interface
├── server.py                # Main FastAPI backend & classification routing
├── escaner_mvp.py           # Core OCR & local AI integration logic
├── config.json.example      # Configuration template for clean setups
├── requirements.txt         # Required Python packages
├── app_icon.ico             # Application window icon
├── .gitignore               # Files and directories excluded from Git tracking
└── README.md                # This documentation file
```

---

## ⚠️ Excluded AI Models and Binaries

To keep the repository lightweight and efficient, the following local folders and files are **explicitly excluded** via `.gitignore`:

- **`bundled_ollama/`**: Contains the local installation of Ollama and downloaded LLM weights. Because model files can be several gigabytes, they should be managed locally by the application's downloader or installed globally.
- **`buzon_entrada/` & `escaneos_salida/`**: Workspace folders where documents are placed for sorting. They are generated automatically on startup.
- **`build/`, `dist/`, and `*.spec`**: Temporary files and output binaries created when packaging the app with PyInstaller.
- **`history.json` & `logs/`**: Personal log history and document records.
