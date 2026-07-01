import customtkinter as ctk
from tkinter import filedialog
import os
import shutil
import datetime
import random
import re
from pdf2image import convert_from_path
import pytesseract
import sys
import json
import urllib.request
# Bypass proxy for all local urllib requests
proxy_handler = urllib.request.ProxyHandler({})
opener = urllib.request.build_opener(proxy_handler)
urllib.request.install_opener(opener)
import threading
import time
import concurrent.futures
import pypdf

def get_base_path():
    """Obtener ruta base, ya sea ejecutando desde python o compilado con PyInstaller"""
    if getattr(sys, 'frozen', False):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))

base_path = get_base_path()
poppler_path = os.path.join(base_path, "poppler", "bin")
tesseract_path = os.path.join(base_path, "tesseract", "tesseract.exe")

# Configurar tesseract para que use el ejecutable local
pytesseract.pytesseract.tesseract_cmd = tesseract_path

class EscanerMVP(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("Smart Scanner MVP")
        self.geometry("500x450")
        ctk.set_appearance_mode("dark")
        
        self.selected_files = []

        # UI Elements
        self.lbl_title = ctk.CTkLabel(self, text="Document Scanner", font=("Arial", 20, "bold"))
        self.lbl_title.pack(pady=20)

        # Frame for buttons
        self.frame_buttons = ctk.CTkFrame(self, fg_color="transparent")
        self.frame_buttons.pack(pady=10)

        self.btn_select = ctk.CTkButton(self.frame_buttons, text="Select PDF", command=self.select_pdf, width=150, height=40)
        self.btn_select.grid(row=0, column=0, padx=10)

        self.btn_select_folder = ctk.CTkButton(self.frame_buttons, text="📁", command=self.select_folder, width=40, height=40, font=("Arial", 20))
        self.btn_select_folder.grid(row=0, column=1, padx=(0, 10))

        self.lbl_file = ctk.CTkLabel(self, text="No file selected", text_color="gray")
        self.lbl_file.pack(pady=5)

        self.btn_process = ctk.CTkButton(self, text="Process Document(s)", command=self.process_documents, state="disabled", width=200, height=40)
        self.btn_process.pack(pady=10)

        self.progress_bar = ctk.CTkProgressBar(self, width=400)
        self.progress_bar.set(0)
        # La ocultamos al inicio y la mostramos al procesar
        self.progress_bar.pack_forget()

        self.lbl_progress_text = ctk.CTkLabel(self, text="", text_color="gray", font=("Arial", 12))
        self.lbl_progress_text.pack(pady=0)

        self.lbl_eta = ctk.CTkLabel(self, text="", text_color="cyan", font=("Arial", 12))
        self.lbl_eta.pack(pady=0)

        self.lbl_status = ctk.CTkLabel(self, text="", text_color="green", font=("Arial", 14))
        self.lbl_status.pack(pady=10)

    def select_pdf(self):
        filepath = filedialog.askopenfilename(
            title="Select PDF",
            filetypes=[("PDF Files", "*.pdf")]
        )
        if filepath:
            self.selected_files = [filepath]
            self.selected_base_folder = os.path.dirname(filepath)
            self.lbl_file.configure(text=os.path.basename(filepath), text_color="white")
            self.btn_process.configure(state="normal")
            self.lbl_status.configure(text="")

    def select_folder(self):
        folder_path = filedialog.askdirectory(title="Select Folder with PDFs")
        if folder_path:
            self.selected_base_folder = folder_path
            pdfs = []
            for root, dirs, files in os.walk(folder_path):
                for f in files:
                    if f.lower().endswith('.pdf'):
                        pdfs.append(os.path.join(root, f))
                        
            if pdfs:
                self.selected_files = pdfs
                self.lbl_file.configure(text=f"Folder: {len(pdfs)} PDFs found", text_color="white")
                self.btn_process.configure(state="normal")
                self.lbl_status.configure(text="")
            else:
                self.lbl_file.configure(text="Folder does not contain PDFs", text_color="red")
                self.btn_process.configure(state="disabled")
                self.selected_files = []

    def process_documents(self):
        if not getattr(self, 'selected_files', []):
            return

        self.btn_process.configure(state="disabled", text="Processing...")
        
        # Mostrar UI de progreso
        self.progress_bar.pack(pady=(10, 5))
        self.progress_bar.set(0)
        self.lbl_progress_text.configure(text=f"0 / {len(self.selected_files)}")
        self.lbl_eta.configure(text="Calculating remaining time...")
        self.lbl_status.configure(text="")
        
        # Iniciar hilo en segundo plano
        threading.Thread(target=self._process_thread, daemon=True).start()

    def _process_thread(self):
        output_dir = "escaneos_salida"
        if not os.path.exists(output_dir):
            os.makedirs(output_dir)

        procesados = 0
        errores = 0
        total_files = len(self.selected_files)
        
        start_time = time.time()
        
        # Función auxiliar para actualizar la UI sin errores
        def safe_ui_update(text_status=None, text_color=None, progress_frac=None, progress_text=None, eta=None):
            if text_status is not None and text_color is not None:
                self.after(0, lambda: self.lbl_status.configure(text=text_status, text_color=text_color))
            if progress_frac is not None:
                self.after(0, lambda: self.progress_bar.set(progress_frac))
            if progress_text is not None:
                self.after(0, lambda: self.lbl_progress_text.configure(text=progress_text))
            if eta is not None:
                self.after(0, lambda: self.lbl_eta.configure(text=eta))
        def process_single_file(filepath):
            try:
                # Lectura Híbrida
                text = ""
                try:
                    reader = pypdf.PdfReader(filepath)
                    if len(reader.pages) > 0:
                        first_page = reader.pages[0]
                        text = first_page.extract_text() or ""
                        clean_text = "".join(text.split())
                        if len(clean_text) <= 50:
                            text = ""
                except Exception as e:
                    print(f"Error al leer PDF nativo {filepath}: {e}")
                
                if not text:
                    # OCR on the first page
                    pages = convert_from_path(filepath, first_page=1, last_page=1, poppler_path=poppler_path)
                    text = pytesseract.image_to_string(pages[0], lang='spa')
                
                # Optimización Crítica: Solo procesar los primeros 800 caracteres en Ollama
                texto_reducido = text[:800]

                # Intelligent call to Ollama (Llama 3)
                prompt = "You are an administrative expert. Analyze the following document snippet and deduce a short, representative title (maximum 4 words) to name the file. Your response must contain ONLY the suggested title, without quotes, explanations, or greetings.\n\nTEXT:\n" + texto_reducido
                
                try:
                    # Detect which port Ollama is running on (11435 for bundled, 11434 for local system)
                    ollama_ports = [11435, 11434]
                    connected_port = None
                    for port in ollama_ports:
                        try:
                            test_req = urllib.request.Request(f"http://127.0.0.1:{port}/")
                            with urllib.request.urlopen(test_req, timeout=1.0) as resp:
                                if resp.status == 200:
                                    connected_port = port
                                    break
                        except Exception:
                            pass
                    
                    if not connected_port:
                        connected_port = 11434 # Fallback to default
                        
                    data = {
                        "model": "llama3",
                        "prompt": prompt,
                        "stream": False
                    }
                    req = urllib.request.Request(f"http://127.0.0.1:{connected_port}/api/generate", json.dumps(data).encode('utf-8'))
                    req.add_header('Content-Type', 'application/json')
                    
                    with urllib.request.urlopen(req, timeout=45) as response:
                        result = json.loads(response.read().decode())
                        raw_title = result.get('response', '').strip()
                        
                        # Limpiar caracteres raros y tomar las primeras palabras (max 30 letras)
                        primera_linea = re.sub(r'[^a-zA-Z0-9_ ]', '', raw_title).strip()
                        extracted_name = primera_linea[:30].replace(' ', '_')
                        if not extracted_name:
                            extracted_name = "Document"
                except Exception as e:
                    print(f"Error connecting to Ollama: {e}")
                    # Fallback: use first non-empty line as title
                    lineas = [line.strip() for line in text.split('\n') if line.strip()]
                    if lineas:
                        primera_linea = re.sub(r'[^a-zA-Z0-9_ ]', '', lineas[0]).strip()
                        extracted_name = primera_linea[:30].replace(' ', '_')
                        if not extracted_name:
                            extracted_name = "Document"
                    else:
                        extracted_name = "Document"

                # Calcular ruta relativa para replicar estructura de carpetas
                rel_path = os.path.relpath(os.path.dirname(filepath), self.selected_base_folder)
                if rel_path == '.' or rel_path == '':
                    final_output_dir = output_dir
                else:
                    final_output_dir = os.path.join(output_dir, rel_path)

                os.makedirs(final_output_dir, exist_ok=True)

                # Rename and move
                date_str = datetime.datetime.now().strftime("%Y-%m-%d")
                random_num = f"{random.randint(0, 9999):04d}"
                new_filename = f"{extracted_name}_{date_str}_{random_num}.pdf"
                output_path = os.path.join(final_output_dir, new_filename)

                shutil.copy(filepath, output_path)
                return True
                
            except Exception as e:
                print(f"Error con archivo {filepath}: {e}")
                return False

        # Ejecución en paralelo usando ThreadPoolExecutor (max 4 a la vez)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            future_to_path = {executor.submit(process_single_file, fp): fp for fp in self.selected_files}
            
            for idx, future in enumerate(concurrent.futures.as_completed(future_to_path)):
                success = future.result()
                if success:
                    procesados += 1
                else:
                    errores += 1
                    
                # Actualizar progreso
                current_idx = idx + 1
                progress_frac = current_idx / total_files
                
                elapsed = time.time() - start_time
                avg_time = elapsed / current_idx
                remaining_time = avg_time * (total_files - current_idx)
                
                m, s = divmod(int(remaining_time), 60)
                h, m = divmod(m, 60)
                eta_str = f"{h}h {m}m {s}s" if h > 0 else f"{m}m {s}s"
                
                safe_ui_update(
                    text_status=f"Processing in parallel... ({current_idx}/{total_files})",
                    text_color="orange",
                    progress_frac=progress_frac,
                    progress_text=f"{current_idx} / {total_files}",
                    eta=f"Approx remaining time: {eta_str}"
                )

        # Finalizado
        self.after(0, lambda: self._finish_processing(procesados, errores))

    def _finish_processing(self, procesados, errores):
        self.btn_process.configure(state="normal", text="Process Document(s)")
        self.lbl_eta.configure(text="")
        if errores == 0:
            self.lbl_status.configure(text=f"✅ {procesados} files successfully saved.", text_color="green")
        else:
            self.lbl_status.configure(text=f"⚠️ {procesados} saved, {errores} errors.", text_color="orange")

if __name__ == "__main__":
    app = EscanerMVP()
    app.mainloop()
