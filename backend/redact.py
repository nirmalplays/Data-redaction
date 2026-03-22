import os
import sys
import re
import fitz
import numpy as np
from PIL import Image, ImageDraw
import pandas as pd
from sentence_transformers import SentenceTransformer, util
from fastapi import FastAPI, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
import shutil

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    allow_credentials=True
)

# ===== OCR =====
USE_DOCTR = False
try:
    from doctr.models import ocr_predictor
    from doctr.io import DocumentFile
    USE_DOCTR = True
except:
    pass

USE_EASYOCR = False
if not USE_DOCTR:
    try:
        import easyocr
        USE_EASYOCR = True
        ocr_reader_easy = easyocr.Reader(['en'], gpu=False)
    except:
        USE_EASYOCR = False

# ===== NLP =====
import spacy
try:
    nlp = spacy.load("en_core_web_sm")
except:
    os.system("python -m spacy download en_core_web_sm")
    nlp = spacy.load("en_core_web_sm")

intent_model = SentenceTransformer("all-MiniLM-L6-v2")

# ===== CONFIG =====
INPUT_PATH = "F-PS-41-25 Kishore Kumar GB Letter of Intent.docx.pdf"
OUTPUT_DIR = "best_redactor_out"
FINAL_PDF = os.path.join(OUTPUT_DIR, "final_redacted.pdf")
CSV_LOG = os.path.join(OUTPUT_DIR, "log.csv")

BOX_PAD = 20   # <<< HUGE FIX (guarantees FULL coverage)
IOU_MERGE = 0.30

COMPANY_KWS = ["pvt", "private", "limited", "technologies", "solutions", "ltd"]
SIGNATURE_KWS = ["signature", "signatory", "signed"]
SALARY_KWS = ["salary", "ctc", "month", "annual"]

# ===== UTIL =====
def merge_boxes(boxes, pad=BOX_PAD, iou_thresh=IOU_MERGE):
    if not boxes:
        return []

    boxes = [tuple(map(int, b)) for b in boxes]
    used = [False] * len(boxes)
    merged = []

    for i in range(len(boxes)):
        if used[i]: continue
        cur = np.array(boxes[i], float)
        used[i] = True

        changed = True
        while changed:
            changed = False
            for j in range(i+1, len(boxes)):
                if used[j]: continue
                other = np.array(boxes[j], float)

                # IoU
                ix1 = max(cur[0], other[0])
                iy1 = max(cur[1], other[1])
                ix2 = min(cur[2], other[2])
                iy2 = min(cur[3], other[3])
                inter = max(0, ix2-ix1) * max(0, iy2-iy1)

                area_c = (cur[2]-cur[0])*(cur[3]-cur[1])
                area_o = (other[2]-other[0])*(other[3]-other[1])
                union = area_c + area_o - inter
                iou = inter / union if union > 0 else 0

                if iou > iou_thresh:
                    cur = np.array([
                        min(cur[0], other[0]),
                        min(cur[1], other[1]),
                        max(cur[2], other[2]),
                        max(cur[3], other[3])
                    ])
                    used[j] = True
                    changed = True

        merged.append((
            int(cur[0]-pad),
            int(cur[1]-pad),
            int(cur[2]+pad),
            int(cur[3]+pad)
        ))

    return merged

def redact_black(img, boxes):
    draw = ImageDraw.Draw(img)
    for (l,t,r,b) in boxes:
        draw.rectangle([l,t,r,b], fill="black")
    return img

# ===== DIGITAL WORD EXTRACTION =====
def extract_words_digital(page):
    raw = page.get_text("words")
    if not raw:
        return "", []

    words = []
    pos = 0
    for (x0,y0,x1,y1,txt,_,_,_) in raw:
        txt = txt.strip()
        if not txt: continue
        start = pos
        end = start + len(txt)
        words.append({
            "text": txt,
            "left": x0,
            "top": y0,
            "width": x1-x0,
            "height": y1-y0,
            "start": start,
            "end": end
        })
        pos = end + 1

    page_text = " ".join(w["text"] for w in words)

    # Fix spans
    cur = 0
    for w in words:
        w["start"] = cur
        w["end"] = cur + len(w["text"])
        cur = w["end"] + 1

    return page_text, words

# ===== OCR =====
def ocr_image(img):
    if USE_DOCTR:
        model = ocr_predictor(pretrained=True)
        doc = DocumentFile.from_pil(img)
        result = model(doc)
        page = result.pages[0]

        words = []
        page_text = ""
        pos = 0

        for block in page.blocks:
            for line in block.lines:
                for word in line.words:
                    text = word.value
                    if not text.strip(): continue
                    x0,y0,x1,y1 = word.geometry
                    w,h = img.size
                    l = int(x0*w); t = int(y0*h)
                    r = int(x1*w); b = int(y1*h)

                    start = pos
                    end = start + len(text)

                    words.append({
                        "text": text,
                        "left": l, "top": t,
                        "width": r-l, "height": b-t,
                        "start": start, "end": end
                    })
                    pos = end + 1
                    page_text += text + " "

        return page_text.strip(), words

    elif USE_EASYOCR:
        results = ocr_reader_easy.readtext(np.array(img))
        words=[]
        page_text=""
        pos=0

        for (bbox, text, conf) in results:
            xs=[p[0] for p in bbox]
            ys=[p[1] for p in bbox]
            l=min(xs); t=min(ys)
            r=max(xs); b=max(ys)
            text=text.strip()
            start=pos; end=start+len(text)
            words.append({
                "text":text,
                "left":l,"top":t,
                "width":r-l,"height":b-t,
                "start":start,"end":end
            })
            pos=end+1
            page_text+=text+" "

        return page_text.strip(), words

    return "", []

# ===== NER + heuristics =====
def detect_spacy_entities(text, words):
    doc = nlp(text)
    boxes=[]
    for ent in doc.ents:
        if ent.label_ in ("PERSON","ORG"):
            s,e = ent.start_char, ent.end_char
            for w in words:
                if not (w["end"]<=s or w["start"]>=e):
                    boxes.append((w["left"], w["top"],
                                  w["left"]+w["width"],
                                  w["top"]+w["height"]))
    return boxes

def detect_company(words):
    boxes=[]
    for w in words:
        if any(k in w["text"].lower() for k in COMPANY_KWS):
            boxes.append((w["left"],w["top"],w["left"]+w["width"],w["top"]+w["height"]))
    return boxes

def detect_signature(words):
    boxes=[]
    for w in words:
        if any(k in w["text"].lower() for k in SIGNATURE_KWS):
            boxes.append((w["left"],w["top"],w["left"]+w["width"],w["top"]+w["height"]))
    return boxes

def detect_salary(text, words):
    boxes=[]
    low=text.lower()
    if any(k in low for k in SALARY_KWS):
        for w in words:
            if any(k in w["text"].lower() for k in SALARY_KWS):
                boxes.append((w["left"],w["top"],w["left"]+w["width"],w["top"]+w["height"]))
    return boxes

# ===== MAIN =====
def process(input_path, prompt):
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    doc = fitz.open(input_path)

    all_images=[]

    for i,page in enumerate(doc):
        print(f"\nPAGE {i+1}")
        is_digital = len(page.get_text("words"))>0

        if is_digital:
            print(" → DIGITAL PAGE")
            text, words = extract_words_digital(page)
            pix = page.get_pixmap(dpi=200)
            img = Image.frombytes("RGB", [pix.width,pix.height], pix.samples)

            # Scale factor
            sx = pix.width / page.rect.width
            sy = pix.height / page.rect.height

            # Detect sensitive elements
            boxes = []
            boxes += detect_spacy_entities(text, words)
            boxes += detect_company(words)
            if "name" in prompt.lower():
                boxes += detect_spacy_entities(text, words)
            if "company" in prompt.lower():
                boxes += detect_company(words)
            if "signature" in prompt.lower():
                boxes += detect_signature(words)
            if "salary" in prompt.lower():
                boxes += detect_salary(text, words)

            # Scale boxes
            scaled=[]
            for (l,t,r,b) in boxes:
                scaled.append((int(l*sx),int(t*sy),int(r*sx),int(b*sy)))

            final = merge_boxes(scaled)
            red = redact_black(img, final)

        else:
            print(" → SCANNED PAGE")
            pix = page.get_pixmap(dpi=200)
            img = Image.frombytes("RGB",[pix.width,pix.height],pix.samples)

            text, words = ocr_image(img)

            boxes=[]
            boxes+=detect_spacy_entities(text, words)
            boxes+=detect_company(words)
            if "name" in prompt.lower():
                boxes+=detect_spacy_entities(text, words)
            if "company" in prompt.lower():
                boxes+=detect_company(words)
            if "signature" in prompt.lower():
                boxes+=detect_signature(words)
            if "salary" in prompt.lower():
                boxes+=detect_salary(text, words)

            final = merge_boxes(boxes)
            red = redact_black(img, final)

        out = os.path.join(OUTPUT_DIR, f"page_{i+1}.png")
        red.save(out)
        all_images.append(red)

    # Export final PDF
    all_images[0].save(FINAL_PDF, save_all=True, append_images=all_images[1:])
    print("\nFINAL REDACTED PDF:", FINAL_PDF)

@app.post("/redact")
async def redact(file: UploadFile = File(...), prompt: str = Form(...)):
    
    input_path = "temp.pdf" ## temporary pdf creation
    
    with open(input_path, "wb") as f:
        shutil.copyfileobj(file.file, f)
        
    process(input_path=input_path, prompt=prompt)
    
    return FileResponse("best_redactor_out/final_redacted.pdf", media_type="application/pdf", filename="redacted.pdf")

# # ===== RUN =====
# if __name__ == "__main__":
#     prompt = input("What do you want to redact? (e.g., name, signature, company)\n> ")
#     process(INPUT_PATH, prompt)
