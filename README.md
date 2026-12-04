# Chatbot tra cứu thủ tục hành chính tỉnh Gia Lai

Hệ thống chatbot hỗ trợ người dân tra cứu thủ tục hành chính bằng ngôn ngữ tự nhiên, kết hợp Retrieval-Augmented Generation (RAG), Hybrid Retrieval và Knowledge Graph.

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/FastAPI-0.141-009688?logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black" alt="React 19" />
  <img src="https://img.shields.io/badge/Vite-8-646CFF?logo=vite&logoColor=white" alt="Vite 8" />
  <img src="https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white" alt="Docker Compose" />
  <img src="https://img.shields.io/badge/PostgreSQL-18-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL 18" />
</p>


<p align="center">
  <img src="docs/assests/screenshots/chatbot-interface.png" alt="Giao diện chatbot tra cứu thủ tục hành chính" width="900" />
</p>

<p align="center"><em>Giao diện tra cứu dành cho người dân</em></p>

> Hệ thống cung cấp thông tin tham khảo và không thay thế Cổng Dịch vụ công Quốc gia hoặc cơ quan nhà nước có thẩm quyền. Người dân cần đối chiếu với nguồn chính thức trước khi thực hiện thủ tục.

## Mục lục

- [Chatbot tra cứu thủ tục hành chính tỉnh Gia Lai](#chatbot-tra-cứu-thủ-tục-hành-chính-tỉnh-gia-lai)
  - [Mục lục](#mục-lục)
  - [1. Giới thiệu](#1-giới-thiệu)
  - [2. Chức năng chính](#2-chức-năng-chính)
  - [3. Kiến trúc tổng thể](#3-kiến-trúc-tổng-thể)
  - [4. Luồng xử lý RAG](#4-luồng-xử-lý-rag)
  - [5. Truy xuất và Knowledge Graph](#5-truy-xuất-và-knowledge-graph)
    - [Hybrid Retrieval](#hybrid-retrieval)
    - [Knowledge Graph](#knowledge-graph)
  - [6. Guardrails](#6-guardrails)
  - [7. Hệ thống FAQ](#7-hệ-thống-faq)
  - [8. Công nghệ sử dụng](#8-công-nghệ-sử-dụng)
  - [9. Cấu trúc thư mục](#9-cấu-trúc-thư-mục)
  - [10. Cài đặt và cấu hình](#10-cài-đặt-và-cấu-hình)
    - [Yêu cầu môi trường](#yêu-cầu-môi-trường)
    - [Cấu hình](#cấu-hình)
    - [Dữ liệu](#dữ-liệu)
  - [11. Khởi chạy hệ thống](#11-khởi-chạy-hệ-thống)
    - [A. Chạy hạ tầng bằng Docker Compose](#a-chạy-hạ-tầng-bằng-docker-compose)
    - [B. Chạy Backend thủ công](#b-chạy-backend-thủ-công)
    - [C. Chạy Frontend thủ công](#c-chạy-frontend-thủ-công)
    - [D. Kiểm tra chất lượng mã nguồn](#d-kiểm-tra-chất-lượng-mã-nguồn)
  - [12. API](#12-api)
  - [13. Thực nghiệm và kết quả](#13-thực-nghiệm-và-kết-quả)
    - [Quy mô dữ liệu](#quy-mô-dữ-liệu)
    - [Bộ đánh giá](#bộ-đánh-giá)
    - [Kết quả nổi bật](#kết-quả-nổi-bật)
  - [14. Triển khai, hạn chế và hướng phát triển](#14-triển-khai-hạn-chế-và-hướng-phát-triển)
    - [Triển khai](#triển-khai)
    - [Hạn chế](#hạn-chế)
    - [Hướng phát triển](#hướng-phát-triển)
  - [Nhóm thực hiện](#nhóm-thực-hiện)

## 1. Giới thiệu

Bài toán đặt ra là giúp người dân tra cứu thông tin thủ tục hành chính tại Gia Lai mà không cần ghi nhớ chính xác mã thủ tục hoặc tên văn bản. Hệ thống tiếp nhận câu hỏi tiếng Việt, xác định thủ tục liên quan, truy xuất thông tin từ nhiều nguồn dữ liệu và trả lời kèm nguồn tham chiếu.

**Đối tượng sử dụng:**

- Người dân, doanh nghiệp cần tra cứu thủ tục hành chính.
- Cán bộ tiếp nhận, hướng dẫn hồ sơ.
- Quản trị viên theo dõi dữ liệu, hội thoại và chất lượng hệ thống.

**Phạm vi:**

- Dữ liệu thủ tục hành chính tỉnh Gia Lai.
- Hỏi đáp một lượt và nhiều lượt.
- Tra cứu theo mã, tên thủ tục, lĩnh vực hoặc tình huống thực tế.
- Hỗ trợ FAQ, tài liệu đính kèm và câu hỏi quan hệ.

## 2. Chức năng chính

| Người dân | Quản trị |
|---|---|
| Hỏi đáp thủ tục bằng ngôn ngữ tự nhiên | Theo dõi tổng quan hệ thống |
| Hỏi đáp nhiều lượt, sử dụng ngữ cảnh hội thoại | Quản lý dữ liệu thủ tục và đoạn nội dung |
| Tra cứu theo mã hoặc tên thủ tục | Quản lý FAQ |
| Xem nguồn tham chiếu và đường dẫn chi tiết | Xem đồ thị tri thức |
| Tải biểu mẫu, tài liệu đính kèm | Kiểm thử truy xuất và luồng hỏi đáp |
| Được hỏi lại khi câu hỏi chưa rõ | Theo dõi lịch sử hội thoại |
| Được từ chối khi ngoài phạm vi | Theo dõi chi phí AI |
| Đánh giá câu trả lời và gửi phản hồi | Quản lý người dùng và phân quyền |
| Nghe câu trả lời bằng giọng nói (TTS) | Quản lý phiên khách và phiên đăng nhập |

<p align="center">
  <img src="docs/assests/screenshots/chat-example.png" alt="Ví dụ hỏi đáp và nguồn tham chiếu" width="900" />
</p>

<p align="center"><em>Ví dụ câu trả lời có nguồn tham chiếu</em></p>

<p align="center">
  <img src="docs/assests/screenshots/admin-interface.png" alt="Giao diện quản trị hệ thống" width="900" />
</p>

<p align="center"><em>Giao diện quản trị dành cho quản trị viên</em></p>

## 3. Kiến trúc tổng thể

Hệ thống được tổ chức thành ba lớp:

| Lớp | Thành phần | Vai trò |
|---|---|---|
| Presentation | React, Vite, Tailwind CSS | Giao diện người dân tại `/` và giao diện quản trị tại `/admin` |
| Application | FastAPI, workflow, RAG, Guardrails, Memory | Tiếp nhận yêu cầu, phân tích, truy xuất, sinh câu trả lời và kiểm soát chất lượng |
| Data | PostgreSQL, Elasticsearch, Qdrant, Neo4j, SeaweedFS, Redis | Lưu dữ liệu gốc, chỉ mục tìm kiếm, vector, đồ thị, tệp và bộ nhớ tạm |

PostgreSQL là nguồn dữ liệu chính (SSOT). Elasticsearch, Qdrant và Neo4j là các chỉ mục phái sinh phục vụ từng kiểu truy xuất; SeaweedFS lưu tệp đính kèm.

<p align="center">
  <img src="docs/assests/diagrams/system-architecture.png" alt="Kiến trúc tổng thể hệ thống chatbot" width="1000" />
</p>

<p align="center"><em>Kiến trúc tổng thể và các thành phần chính</em></p>

## 4. Luồng xử lý RAG

Luồng xử lý chính gồm năm bước:

1. **Tiếp nhận:** chuẩn hóa câu hỏi, kiểm tra Guardrails và nạp ngữ cảnh hội thoại.
2. **Phân tích:** xác định thủ tục, thực thể, phạm vi và nhu cầu thông tin.
3. **Truy xuất:** tra cứu PostgreSQL, Elasticsearch, Qdrant và Neo4j theo kế hoạch.
4. **Kiểm chứng:** chuẩn hóa evidence, kiểm tra độ phủ và bổ sung nguồn nếu cần.
5. **Tổng hợp:** tạo ngữ cảnh, sinh câu trả lời, gắn citation và trả kết quả.

Không phải mọi câu hỏi đều đi qua toàn bộ pipeline. Hệ thống có các nhánh riêng cho FAQ, câu hỏi cần hỏi lại, câu hỏi ngoài phạm vi và câu hỏi quan hệ.

<p align="center">
  <img src="docs/assests/diagrams/rag-workflow.png" alt="Luồng xử lý RAG của hệ thống" width="950" />
</p>

<p align="center"><em>Luồng xử lý câu hỏi RAG</em></p>

## 5. Truy xuất và Knowledge Graph

### Hybrid Retrieval

Hệ thống kết hợp hai tín hiệu:

- **BM25 trên Elasticsearch:** phù hợp với mã thủ tục, từ khóa và cụm từ chính xác.
- **Vector Search trên Qdrant:** phù hợp với cách diễn đạt tự nhiên và tương đồng ngữ nghĩa.

Kết quả hai nhánh được hợp nhất bằng Reciprocal Rank Fusion (RRF), sau đó có thể qua bước reranking để chọn các đoạn phù hợp nhất. Hệ thống cũng kiểm tra độ phủ của evidence trước khi sinh câu trả lời.

<p align="center">
  <img src="docs/assests/diagrams/retrieval-pipeline.png" alt="Luồng truy xuất, hợp nhất và kiểm tra bằng chứng" width="700" />
</p>

<p align="center"><em>Lớp truy xuất, hợp nhất và kiểm tra bằng chứng</em></p>

### Knowledge Graph

Neo4j lưu các thực thể và quan hệ nghiệp vụ của thủ tục hành chính, gồm:

- Thủ tục.
- Cơ quan ban hành và cơ quan thực hiện.
- Văn bản pháp lý và quyết định ban hành.
- Lĩnh vực, cấp thực hiện, trạng thái.
- Đối tượng thực hiện, kết quả xử lý.
- Thủ tục cha – thành phần và thủ tục liên quan.

Knowledge Graph phù hợp với câu hỏi quan hệ như “thủ tục này do cơ quan nào ban hành”, “thủ tục nào thuộc lĩnh vực X” hoặc “thủ tục này gồm những thủ tục thành phần nào”. Graph không thay thế tìm kiếm văn bản mà bổ sung một cách truy vấn khác cho dữ liệu có cấu trúc.

## 6. Guardrails

Guardrails kiểm soát cả đầu vào và đầu ra:

**Đầu vào:**

- Chuẩn hóa và giới hạn độ dài câu hỏi.
- Che các thông tin cá nhân nhạy cảm như số điện thoại, CCCD, email, địa chỉ.
- Phát hiện prompt injection.
- Đánh giá nội dung nguy hiểm hoặc trái pháp luật.

**Đầu ra:**

- Loại bỏ nhãn nội bộ và chuẩn hóa khoảng trắng.
- Lọc citation không thuộc đúng thủ tục.
- Giữ nguyên nội dung và URL hợp lệ; mặc định không cắt câu trả lời theo độ dài.

Các quyết định Guardrails được ghi log để phục vụ kiểm tra và đánh giá.

<p align="center">
  <img src="docs/assests/diagrams/guardrails-workflow.png" alt="Sơ đồ Guardrails đầu vào và đầu ra" width="850" />
</p>

<p align="center"><em>Luồng Guardrails của hệ thống</em></p>

## 7. Hệ thống FAQ

FAQ giúp trả lời nhanh các câu hỏi phổ biến mà không cần chạy toàn bộ pipeline RAG. Hệ thống hỗ trợ:

- **FAQ gắn với thủ tục:** câu hỏi thường gặp theo từng thủ tục.
- **FAQ toàn cục:** câu hỏi phổ biến không gắn với một thủ tục cụ thể.
- **FAQ gợi ý:** gợi ý câu hỏi tiếp theo dựa trên ngữ cảnh.
- **Câu gần giống FAQ:** không nhận nhầm thành FAQ nếu không đủ điều kiện.

Dữ liệu FAQ được lưu trong PostgreSQL và chỉ mục vector trên Qdrant; câu hỏi được chọn trực tiếp hoặc tra cứu ngữ nghĩa tùy trường hợp.

<p align="center">
  <img src="docs/assests/diagrams/faq-workflow.png" alt="Luồng xử lý câu hỏi FAQ" width="700" />
</p>

<p align="center"><em>Luồng xử lý FAQ</em></p>

## 8. Công nghệ sử dụng

| Thành phần | Công nghệ | Vai trò |
|---|---|---|
| Frontend | React 19, TypeScript, Vite 8, Tailwind CSS 4 | Giao diện người dân và quản trị |
| Backend | Python 3.12, FastAPI, Pydantic 2, SQLAlchemy 2, LangGraph | API, workflow và nghiệp vụ |
| AI | Qwen, DeepSeek | Router, embedding, reranking và sinh câu trả lời |
| Retrieval | Elasticsearch 9.5, Qdrant 1.19 | BM25, vector search và RRF |
| Knowledge Graph | Neo4j 5 | Lưu thực thể và quan hệ thủ tục |
| Database | PostgreSQL 18 | Nguồn dữ liệu chính |
| File Storage | SeaweedFS 4.50 | Lưu tài liệu, biểu mẫu đính kèm |
| Cache / Rate limit | Redis 7 | Bộ nhớ tạm và giới hạn tần suất |
| Deployment | Docker Compose, Nginx, Cloudflare Tunnel | Đóng gói và triển khai |

## 9. Cấu trúc thư mục

```text
tra_cuu_tthc/
├── backend/
│   ├── app/
│   │   ├── api/            # API người dân và quản trị
│   │   ├── auth/           # Đăng nhập, phiên, phân quyền
│   │   ├── guardrails/     # Kiểm soát đầu vào/đầu ra
│   │   ├── memory/         # Bộ nhớ hội thoại
│   │   ├── rag/            # Retrieval, Graph, FAQ, evidence
│   │   └── workflow/       # LangGraph workflow
│   └── tests/
├── frontend/
│   └── src/
│       ├── api/            # Client gọi backend
│       ├── components/     # Thành phần giao diện
│       └── pages/          # Trang người dân và quản trị
├── data_pipeline/          # Thu thập, chuẩn hóa, chunk dữ liệu
├── scripts/                # Nạp dữ liệu, index, build graph
├── data/                   # Dữ liệu thô, chuẩn hóa và đã xử lý
├── docs/
│   └── assests/
│       ├── diagrams/       # Sơ đồ kiến trúc và quy trình
│       └── screenshots/    # Ảnh giao diện
├── evaluation/             # Bộ câu hỏi và kết quả đánh giá
├── compose.yaml            # Hạ tầng phát triển
├── docker-compose.prod.yml # Triển khai đầy đủ
└── README.md
```

## 10. Cài đặt và cấu hình

### Yêu cầu môi trường

- Python 3.12 trở lên.
- Node.js 22 LTS trở lên và npm.
- Docker và Docker Compose.
- PostgreSQL, Elasticsearch, Qdrant, Neo4j và SeaweedFS.
- API key cho các dịch vụ mô hình AI.

### Cấu hình

```powershell
Copy-Item .env.example .env
```

Hoặc trên Linux/macOS:

```bash
cp .env.example .env
```

Điền các nhóm cấu hình chính trong `.env`:

```text
APP_ENV, DEBUG, SECRET_KEY
DATABASE_URL
REDIS_URL
NEO4J_URL, NEO4J_USERNAME, NEO4J_PASSWORD
ELASTICSEARCH_HOST
QDRANT_HOST
S3_ENDPOINT và thông tin SeaweedFS
QWEN_API_KEY, DEEPSEEK_API_KEY
EMBEDDING_MODEL_NAME, ROUTER_MODEL_NAME, RERANKER_MODEL_NAME, SYNTHESIZER_MODEL_NAME
```

Không commit `.env`, API key, mật khẩu hoặc token vào repository.

### Dữ liệu

Dữ liệu đã chuẩn hóa nằm trong `data/json_normalized/`; chunk đã xử lý nằm trong `data/processed/`. Các script nạp và xây chỉ mục nằm trong `scripts/`, gồm nhóm chính:

```text
prepare_data.py       chuẩn bị dữ liệu
load_postgres.py      nạp dữ liệu vào PostgreSQL
build_chunks.py       tạo chunk nội dung
index_search_stores.py tạo chỉ mục Elasticsearch/Qdrant
index.py              đánh chỉ mục tổng hợp
```

Chỉ nạp lại dữ liệu khi có thay đổi nguồn; dữ liệu hiện có đã được chuẩn bị cho bộ thủ tục của dự án.

## 11. Khởi chạy hệ thống

### A. Chạy hạ tầng bằng Docker Compose

```bash
docker compose up -d
```

Lệnh này khởi chạy Elasticsearch, Qdrant và SeaweedFS. PostgreSQL và Neo4j cần được cung cấp sẵn hoặc chạy bằng cấu hình tương ứng. Redis có thể bật bằng profile `cache`:

```bash
docker compose --profile cache up -d
```

### B. Chạy Backend thủ công

```bash
uv sync
uv run uvicorn backend.app.main:app --reload --host 0.0.0.0 --port 8000
```

Kiểm tra:

```text
http://localhost:8000/health
```

### C. Chạy Frontend thủ công

```bash
cd frontend
npm ci
npm run dev
```

Truy cập:

```text
Người dân:  http://localhost:5173/
Quản trị:   http://localhost:5173/admin
```

Vite tự chuyển tiếp các tiền tố API `/chat`, `/search`, `/procedures`, `/api/v1`, `/api/admin` và `/health` đến backend tại cổng `8000`.

### D. Kiểm tra chất lượng mã nguồn

```bash
uv run pytest -q
uv run ruff check backend scripts

cd frontend
npm run typecheck
npm run build
```

## 12. API

Backend sử dụng các nhóm endpoint chính:

| Nhóm | Tiền tố | Chức năng |
|---|---|---|
| Chat | `/chat`, `/chat/stream` | Hỏi đáp thường và SSE streaming |
| Auth | `/api/v1/auth` | Đăng nhập, làm mới phiên, đăng xuất, thông tin người dùng |
| FAQ | `/api/v1/faq` | Gợi ý và tra cứu FAQ |
| Hội thoại | `/api/v1/chat-sessions` | Quản lý phiên và tin nhắn |
| Quản trị | `/api/admin` | Dữ liệu, FAQ, đồ thị, hội thoại, chi phí, người dùng |
| Sức khỏe | `/health` | Kiểm tra trạng thái dịch vụ |

- Xác thực dùng JWT; khu vực quản trị yêu cầu role `admin`.
- Phiên khách được hỗ trợ cho người dùng chưa đăng nhập.
- Swagger UI có tại `/docs` trong môi trường phát triển. Production tắt `/docs`, `/redoc` và `/openapi.json`.

## 13. Thực nghiệm và kết quả

### Quy mô dữ liệu

```text
1.874 thủ tục hành chính
15 nhóm lĩnh vực
24.512 chunk nội dung
```

### Bộ đánh giá

- 500 câu đánh giá toàn hệ thống: 300 DEV và 200 TEST.
- 400 câu RAGAS: 250 DEV và 150 TEST.

### Kết quả nổi bật

- Tỷ lệ xử lý đúng: **94,67%** trên DEV và **95%** trên TEST.
- Hybrid Retrieval cải thiện so với BM25; trên TEST đạt nDCG@10 **0,8630**, nhỉnh hơn Vector Search nhưng mức chênh lệch không lớn.
- Knowledge Graph vượt trội ở nhóm câu hỏi quan hệ, đặc biệt về Relation Accuracy và Coverage.
- RAGAS TEST ghi nhận Faithfulness **0,6835**, Answer Relevancy **0,8159**, Context Recall **0,8536**.

## 14. Triển khai, hạn chế và hướng phát triển

### Triển khai

Môi trường production sử dụng Docker Compose trên VPS Linux, gồm PostgreSQL, Elasticsearch, Qdrant, Neo4j, SeaweedFS, Redis, backend và frontend Nginx. Cloudflare Tunnel là thành phần tùy chọn để public dịch vụ mà không mở trực tiếp cổng backend.

```bash
docker compose -f docker-compose.prod.yml up -d --build
```

Cấu hình production cần `.env` riêng, `ALLOWED_HOSTS`, `CORS_ORIGINS`, mật khẩu dịch vụ và cấu hình SeaweedFS. Không đưa IP, token, mật khẩu hoặc domain nội bộ vào README.

### Hạn chế

- Dữ liệu thủ tục chưa tự động đồng bộ định kỳ.
- Câu trả lời có thể còn dài và chưa tối ưu cho mọi cách diễn đạt địa phương.
- Một số câu hỏi phức tạp vẫn cần hỏi lại hoặc có thể bỏ sót ý.
- Bộ đánh giá người dùng còn giới hạn về quy mô.
- Chưa có ứng dụng di động native.

### Hướng phát triển

- Tự động cập nhật và kiểm tra thay đổi dữ liệu thủ tục.
- Tối ưu RAG, reranking và chất lượng câu trả lời.
- Mở rộng xử lý tài liệu đa phương thức và tương tác bằng giọng nói.
- Nâng cao khả năng hiểu ngữ cảnh địa phương.
- Mở rộng đa nền tảng và cá nhân hóa trải nghiệm.

## Nhóm thực hiện

| Thành viên | Vai trò |
|---|---|
| Bùi Xuân Huy | Sinh viên thực hiện |
| Nguyễn Anh Khoa | Sinh viên thực hiện |

Dự án được thực hiện trong khuôn khổ báo cáo thực tập tốt nghiệp tại Trường Đại học Kinh tế - Đại học Đà Nẵng.
