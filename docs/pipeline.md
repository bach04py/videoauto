# Đường ống videoauto: từ kịch bản tới mp4

Tài liệu này được viết bằng cách đọc mã nguồn (commit `f30bcb1` cộng các thay đổi chưa commit ngày
2026-12-01: gộp lệnh occ, proxy render). Không chép từ README. Chỗ README nói khác mã được ghi ở
mục 5.

Mỗi khẳng định có một nhãn cho biết nguồn:

- **[MÃ]**: đọc thẳng từ mã. Có ghi `tệp:dòng` hoặc tên hàm.
- **[ĐO]**: đo trên dữ liệu thật của máy này ngày 2026-12-01. Nguồn là `output/.index/`: 15 clip
  Sony 4K, 28 shot.
- **[SUY]**: suy ra từ mã, chưa kiểm bằng dữ liệu.

---

## 1. Sơ đồ tổng thể

### 1.1 Ba lối vào

| Lối vào | Hàm vào | Thư mục chỉ mục | Kế hoạch / video ghi ở đâu |
|---|---|---|---|
| `python -m videoauto.watch` (thả kịch bản) | `watch.Watcher.build` → `run.run_pipeline` | `<output>/.index/` | `<output>/<tên>.plan.json`, `<output>/<tên>.mp4` |
| `python -m videoauto.run <thư mục>` | `run._run` → `run.run_pipeline` | `<out>/index/` (không có dấu chấm) | `<out>/plan.json`, `<out>/final.mp4` |
| Ba lệnh rời: `videoauto.index` → `videoauto.plan` → `videoauto.build` | `index.main`, `plan.main`, `build.main` | `--out` của lệnh index, mặc định `.index/` | theo tham số |

Hệ quả [MÃ]: watch và run dùng **hai bộ cache chỉ mục khác nhau** cho cùng một thư mục footage. Mỗi
bộ tốn lượt gọi model riêng cho lần lập chỉ mục đầu.

### 1.2 Luồng của watcher (thả `.txt` vào thư mục kịch bản)

Ký hiệu ở cột phải: **[MODEL]** là chỗ gọi model, **[OCC]** là chỗ chạy `node … cli/main.ts`
(OpenChatCut), **[FFMPEG]** và **[FFPROBE]** là chỗ chạy ffmpeg/ffprobe.

```
 THẢ  kich-ban.txt  vào <scripts>/
   │
   ▼
┌─ watch.Watcher.ready ─────────────────────────────────────────────────────────────┐
│ vào : thư mục kịch bản (watchdog + quét lại mỗi 10 s)                             │
│ ra  : tệp có kích thước và mtime đứng yên ≥ 3 s (SETTLE_SECONDS)                   │
└──────────────────────────────────────────────────────────────────────────────────┘
   │
   ▼
┌─ watch.Watcher.claim ─────────────────────────────────────────────────────────────┐
│ GHI : chuyển tệp sang <output>/processing/<tên>.txt (os.replace)                  │
└──────────────────────────────────────────────────────────────────────────────────┘
   │
   ▼
┌─ watch.Watcher.build ─────────────────────────────────────────────────────────────┐
│ đọc kịch bản (UTF-8); features.check_text_overlays (đối chiếu dòng TEXT: với      │
│ catalogue.json, chưa đụng tới footage)                                            │
│ GHI : <output>/.logs/<thời điểm>-<tên>.log                                        │
│ indexer.collect(footage, .index) → danh sách Source (video, hoặc music nếu nằm    │
│        trong thư mục con tên "music")                                             │
└──────────────────────────────────────────────────────────────────────────────────┘
   │
   ▼
┌─ run.run_pipeline ────────────────────────────────────────────────────────────────┐
│ duration.effective: độ dài = mốc thời gian của nhịp cuối kịch bản, không có thì    │
│        lấy brief.duration; phải nằm trong 5–180 s                                 │
│ duration.raw_footage_seconds: ffprobe từng tệp, dừng khi đủ          [FFPROBE]    │
│        thiếu footage (< min_material_ratio × độ dài) → dừng trước khi gọi model   │
└──────────────────────────────────────────────────────────────────────────────────┘
   │
   ▼
┌─ [1] indexer.Indexer.run ─────────────────── (chi tiết ở mục 2) ──────────────────┐
│ vào : danh sách Source, cấu hình videoauto.toml + mục whisper: của config.yaml     │
│ mỗi tệp: sha256 (bỏ qua đọc lại nhờ hashes.memo)                                   │
│   trúng cache .index/<sha>.json → bỏ qua, 0 lượt model                            │
│   trượt: probe                                                       [FFPROBE]    │
│        → normalize.ensure (chỉ khi có thẻ xoay)                      [FFMPEG]     │
│        → proxy.make_proxy 640 px (nguồn > 1280 px)                   [FFMPEG]     │
│        → crop.detect_crop                                            [FFMPEG]     │
│        → frames.analyse (cắt cảnh + chuyển động)                     [FFMPEG pipe]│
│        → quality.detect (đen / đứng hình / im lặng)                  [FFMPEG]     │
│        → audio.load_audio → Whisper (nếu bật) → peak_times           [FFMPEG]     │
│        → keyframes.for_shot (mỗi shot 1–2 ảnh JPG)                   [FFMPEG]     │
│        → contact_sheet.build (3x3)                                   [FFMPEG]     │
│        → Captioner: 1 lượt cho mỗi sheet 9 ô                         [MODEL]      │
│ GHI : <idx>/<sha256>.json, <idx>/frames/<sha>/sNN_k.jpg,                          │
│       <idx>/normalized/<sha>.mp4 (nếu có thẻ xoay), <idx>/hashes.memo             │
│       (tạm: proxy .mkv và contact sheet trong %TEMP%/videoauto_*, xoá ngay)       │
└──────────────────────────────────────────────────────────────────────────────────┘
   │
   ▼
┌─ soundtrack.index_library (chỉ khi có audio_dir) ─────────────────────────────────┐
│ độ dài + tempo của từng tệp âm thanh (tempo cần librosa)            [FFPROBE]     │
│ GHI : <idx>/audio/<sha>.json, <idx>/audio/hashes.memo                             │
└──────────────────────────────────────────────────────────────────────────────────┘
   │
   ▼
┌─ [2] planner.planner.make_plan ───────────────────────────────────────────────────┐
│ load_material: đọc mọi <idx>/*.json khớp schema, giữ tệp có cùng tên VÀ cùng       │
│        sha256 với một tệp trong footage_dir                                       │
│ thiếu footage dùng được (bỏ shot black/frozen) → reject, không gọi model          │
│ build_prompt: TOÀN BỘ shot của mọi tệp thành văn bản + brand + style + kịch bản    │
│        + LUT / hiệu ứng / chuyển cảnh / template / âm thanh                       │
│ provider.complete(prompt): 1 lượt, chỉ văn bản, không có ảnh         [MODEL]      │
│ assemble + validate_plan (2 lượt) → EditPlan                                      │
│ GHI : <output>/<tên>.plan.json (ghi .tmp rồi os.replace)                          │
└──────────────────────────────────────────────────────────────────────────────────┘
   │  tier == reject → dừng
   │  features.check_plan_text: mỗi dòng TEXT: phải có overlay, thiếu → dừng
   ▼
┌─ [3] builder.Builder.build ───────────────────────────────────────────────────────┐
│ _check_media: tìm tệp trong footage_dir theo TÊN, khớp sha256                     │
│ _make_proxies: mỗi clip một proxy render 1080p (nguồn lớn hơn khung) [FFMPEG]     │
│        GHI <data_dir>/render-proxy/<sha>-<fps>-<a>-<b>-<WxH>[c]-v2.mp4             │
│ occ project new                                                      [OCC]        │
│ vòng "nhập": import_asset từng proxy (import_folder chỉ khi có clip   [OCC]        │
│        không có proxy), tạo track overlay/logo/âm thanh                           │
│ vòng "đặt": một edit_item chứa mọi clip; overlay; logo; âm thanh      [OCC]        │
│ read_timeline tìm overlay vừa thêm                                    [OCC]        │
│ vòng "hoàn thiện": fill, LUT/hiệu ứng, chuyển cảnh, fade, tắt tiếng,  [OCC]        │
│        chữ overlay, vị trí logo, mức âm thanh                                     │
│ occ render --resolution --fps --bitrate                               [OCC]       │
│        (bên trong: Remotion + Chrome + ffmpeg của Remotion)                       │
│ render_problem: độ dài tệp xuất so với timeline                      [FFPROBE]    │
│ gpu.verify: bộ mã hoá đã dùng                                                     │
│ GHI : <output>/<tên>.mp4, <data_dir>/render-times.json,                           │
│       <data_dir>/media/uploads/* (OpenChatCut tự ghi), project-store sqlite       │
└──────────────────────────────────────────────────────────────────────────────────┘
   │
   ▼
┌─ build.finish_build ──────────────────────────────────────────────────────────────┐
│ GHI : <output>/<tên>.mp4.build.json (mọi lệnh occ, kết quả, thời gian, cảnh báo)   │
│ lỗi → video đổi tên thành <tên>.loi.mp4, không bao giờ xoá                        │
└──────────────────────────────────────────────────────────────────────────────────┘
   │
   ▼
 watch: kịch bản chuyển sang <output>/done/ (hoặc failed/ kèm <tên>.loi.txt);
        một dòng ghi vào <output>/.logs/runs.log
```

Trước bước [1], `preflight.check_tools` chạy các kiểm tra sau [MÃ]:

- ffmpeg/ffprobe có mặt;
- `Occ.check` (Node, tsx, repo);
- `gpu.choose` (mã hoá thử, mỗi lần khoảng 1 giây, kết quả giữ trong tiến trình);
- `occ_catalogue.ensure`: tạo lại `catalogue.json` qua **[OCC]** khi vân tay OpenChatCut đổi;
- `provider.check`.

### 1.3 Tóm tắt ba loại lời gọi ngoài

| Loại | Ở đâu | Số lần |
|---|---|---|
| **[MODEL]** mô tả ảnh | `vision/captioner.py` `_caption_batch` → `provider.describe` | 1 lượt cho mỗi contact sheet (≤ 9 keyframe), cộng tối đa 2 lần thử lại cho shot trả lời sai định dạng; song song `vision.concurrency` = 3 |
| **[MODEL]** lập kế hoạch | `planner/planner.py` `make_plan` → `provider.complete` | đúng 1 lượt, chỉ văn bản |
| **[OCC]** | `builder/occ.py` `Occ.run` / `Occ.run_ops`; `occ_catalogue.generate`; `gpu` | mỗi bản dựng 6 tiến trình: project new, 3 vòng `edit --ops`, read_timeline, render |
| **[FFMPEG]** | `normalize.py`, `proxy.py`, `crop.py`, `frames.py`, `quality.py`, `audio.py`, `keyframes.py`, `vision/contact_sheet.py`, `render_proxy.py`; bên trong occ render là ffmpeg của Remotion | lập chỉ mục mỗi tệp mới: 1 proxy + 1 cropdetect + 1 lượt phân tích khung + 1 lượt black/freeze/silence + 1 lần đọc âm thanh + 1–2 lệnh trích keyframe cho mỗi shot; mỗi sheet thêm 1 lệnh |
| **[FFPROBE]** | `probe.py` (gọi ở khắp nơi), `render_proxy.video_start` | nhiều |

---

## 2. Khối lập chỉ mục (`videoauto/indexer.py` và các module nó gọi)

### 2.1 Tệp nào được phân tích

Theo `Indexer._analyse_video` [MÃ]:

1. Bỏ qua đọc tệp nhờ `hashes.memo`. `sha256_of`: trúng memo khi đường dẫn, kích thước và mtime_ns
   đều khớp.
2. **Có thẻ xoay** (`probe.rotation % 360 ≠ 0`): `normalize.ensure` mã hoá lại một lần thành hình
   đứng thẳng (libx264 preset fast, crf 17), lưu ở `<idx>/normalized/<sha>.mp4`. Mọi phân tích sau
   đó dùng bản này. Thẻ được đọc từ `side_data_list[].rotation`; nếu có `tags.rotate` thì thẻ này
   **ghi đè** (`probe.py:64-65`).
3. **Nguồn có cạnh dài > 1280 px**: `proxy.make_proxy` giải mã **một lần** thành bản 640 px rộng
   (libx264 ultrafast, crf 20, GOP 30, âm thanh chép nguyên, đuôi .mkv). Cắt cảnh, chuyển động,
   viền đen, đen/đứng hình/im lặng và âm thanh đều được đo trên bản này. **Keyframe vẫn lấy từ
   nguồn**, hoặc từ bản đã chuẩn hoá.

### 2.2 Từng đại lượng trong tệp chỉ mục

#### Mức tệp

| Trường | Đo bằng gì, ở hàm nào | Hằng số | Sai khi nào, sai về hướng nào |
|---|---|---|---|
| `duration` | ffprobe `format.duration`, không có thì `stream.duration` (`probe.probe`) | làm tròn 3 chữ số | Tệp hỏng thì dừng có báo lỗi, không đoán. |
| `fps` | `avg_frame_rate`, không có thì `r_frame_rate` (`probe.probe`) | ngoài (0, 1000) → 30 | Với VFR (điện thoại), fps trung bình được dùng để đổi số khung sang giây (`frames.analyse` dùng `-fps_mode cfr -r fps`, nên ffmpeg nhân đôi hoặc bỏ khung). Mốc cắt có thể lệch vài khung [SUY]. |
| `width`, `height`, `orientation` | ffprobe; đổi chỗ w/h khi thẻ xoay ±90 (`probe.probe`) | `vertical` nếu h > w | **Sai hẳn với clip quay dọc không có thẻ xoay**: ghi `horizontal`. [ĐO]: cả 15 clip Sony đều `3840x2160 horizontal`, keyframe nằm nghiêng (xem `output/.index/frames/`). `orientation` là của **cả khung hình**, không tính viền đen; prompt mô tả ảnh thì dùng hướng của phần hình bên trong viền (`picture`, `indexer.py:203-204`). |
| `normalized` | có khi tệp có thẻ xoay | — | Không có với clip không thẻ xoay (xem dòng trên). |
| `has_speech` | `bool(segments)` từ Whisper | — | Whisper tắt (mặc định) thì luôn `false`. "Không nghe thấy" và "không bật nghe" không phân biệt được. |
| `audio.has_audio` | probe có luồng âm thanh | — | Đúng. |
| `audio.has_music`, `audio.bpm` | **không đo**: luôn `null` với video (`indexer.py:249`) | — | Trường luôn rỗng. |
| `audio.peak_times` | `audio.peak_times`: đỉnh của đường RMS | hop 0,05 s; đỉnh > 0,3 × max; cách nhau ≥ 1 s; tối đa 8 | **Không bên nào đọc** (planner, builder đều không dùng) [MÃ]. |
| `quality.usable_shots`, `rejected` | `_finish_video`: shot có cờ `black` hoặc `frozen` bị loại | REJECTING = {black, frozen} | Thừa hưởng mọi sai số của cờ `black`/`frozen`. |
| `quality.notes` | ghi chú tiếng Việt cho từng cờ | — | — |

#### Mức shot

| Trường | Đo bằng gì, ở hàm nào | Hằng số | Sai khi nào, sai về hướng nào |
|---|---|---|---|
| **shot** (`id`, `start`, `end`) | PySceneDetect `ContentDetector` trên khung 320 px rộng giải mã từ proxy 640 px (`frames.analyse`); `keep_cuts` gộp mảnh đuôi; `shot_spans` | `threshold` 27,0; `min_scene_len` 15 khung; điểm cắt trong 15 khung cuối bị bỏ | **Lỡ cắt** (một shot quá dài): mỗi tệp của máy ảnh là một cú bấm máy, đổi cảnh trong cùng cú bấm thường từ từ. [ĐO]: 10/15 tệp chỉ có 1 shot, trung vị 12,3 s, dài nhất 47,6 s. **Cắt thừa** [SUY]: lia nhanh, đèn nháy hay vật che ống kính làm ContentDetector vượt ngưỡng 27. |
| `keyframes` | `keyframes.keyframe_times`: shot ≤ 8 s lấy 1 ảnh ở giữa; > 8 s lấy 2 ảnh ở 1/3 và 2/3 | `second_frame_after` 8,0 s; `max_side` 768 px; JPG `-q:v 3`; `-ss` trước `-i` | **Tối đa 2 ảnh cho mọi độ dài shot**: shot 47,6 s chỉ có 2 khoảnh khắc. Những gì ngoài 2 khoảnh khắc đó, caption/sharpness/shot_size đều không thấy. |
| `caption` | Model nhìn contact sheet 3x3 (`vision/captioner.py`); mỗi ô 400x400 (`contact_sheet.CELL`); prompt cho biết hướng hình và **nhãn camera đã đo**, kèm câu "Do not invent camera movement" | 9 ô mỗi sheet; thử lại 2 lần; trả lời phải có đủ `caption`, `subjects`, `shot_size` hợp lệ | (1) Ảnh nhỏ: keyframe 768 px bị thu vào ô 400 px. Khung 16:9 chỉ còn khoảng 400x225, chi tiết nhỏ khó đọc. (2) Model được dặn lặp lại nhãn camera, nên **lỗi của `camera` đi thẳng vào câu caption**. [ĐO]: 28/28 caption chứa đúng cụm từ của nhãn ("máy quay đứng yên", "máy cầm tay hơi rung", "máy zoom"). (3) Mô tả 1–2 khoảnh khắc nhưng áp cho cả shot. (4) Shot đen mà keyframe trống thì gán câu cố định "Khung hình đen…" và không gọi model (`quality.is_blank`: std < 3 và mean < 30). |
| `subjects` | cùng lượt gọi model | 1–5 danh từ tiếng Anh | **Không bên nào đọc**: planner không đưa vào prompt (`planner.py:140-143`). Tốn token mà không dùng. |
| `shot_size` | cùng lượt gọi model | 5 giá trị | Model đoán từ ảnh 400 px. [ĐO]: 17/28 shot là `medium`, model hay chọn giá trị giữa [SUY]. Với hình nằm nghiêng, model vẫn phải đoán cỡ cảnh trên hình xoay ngang. |
| `camera` | `frames._tile_fit` + `frames.camera_movement`: mỗi cặp mẫu (~6 cặp/s) chia lưới 3x3; mỗi ô đo độ dời bằng phase correlation; khớp `dời = t + s × vị trí` | xem bảng 2.3 | Mẫu "không đồng thuận" bị coi là **máy đứng yên**. Lia qua lại hai chiều thì tổng độ dời gần 0, ra `handheld` hoặc `static`. **`tracking` không bao giờ được trả về.** Cảnh nhòe chuyển động (máy rung, chủ thể lớn chiếm khung) làm ô phẳng hoặc phản hồi thấp, nên không đủ 4 ô và mẫu bị loại, nghiêng về `static` [SUY]. |
| `motion` | `frames.motion_level`: trung bình hiệu xám tuyệt đối giữa hai mẫu cách nhau `round(fps/6)` khung (5 khung ở 29,97 fps), trên khung 320 px, rồi `1 − exp(−d/10)` | SAMPLE_FPS 6; chia 10 | **Bão hoà**. [ĐO]: footage 4K có trung vị 0,935, thấp nhất 0,82, 20/28 shot ≥ 0,9. 0,935 ứng với d ≈ 27 mức xám. Công thức không phụ thuộc trực tiếp vào độ phân giải. Thủ phạm là thang chia 10 quá nhỏ so với hiệu giữa hai khung **cách nhau 1/6 s** của cảnh nhiều chi tiết, máy cầm tay. Hiệu đó gộp cả rung máy lẫn chuyển động chủ thể. Ngoài việc in ra prompt, không quy tắc nào dùng `motion`. |
| `sharpness` | `quality.sharpness`: thu ảnh keyframe về 480 px rộng, chia lưới 3x3, lấy **phương sai Laplacian của ô nét nhất**; shot lấy **max** qua các keyframe (`indexer.py:212`) | 480 px; 3x3 | (1) Chỉ đo ở 1–2 keyframe chứ không ở đoạn in/out được chọn. (2) Phụ thuộc mạnh vào **nội dung**: ô có kết cấu (lưới sắt, sọc, chữ) cho giá trị cao, ô trơn (da, tường) cho giá trị thấp dù nét. [ĐO]: 94 → 3475 trên cùng một buổi quay. (3) Shot zoom bị nhòe đúng lúc chụp keyframe nên điểm thấp: C0149 `zoom` có 94, các shot khác trung vị khoảng 1256. |
| `transcript` | Whisper (`speech.Transcriber`), chỉ khi `whisper.model` khác `off`; VAD trước, < 0,5 s lời nói thì coi là không có; giữ các đoạn chồng lên shot (giờ tuyệt đối) | `min_speech_seconds` 0,5; `beam_size` 5; ngôn ngữ tự dò | Mặc định **tắt**, nên luôn `null`. [ĐO]: 0/28 shot có transcript. Lỗi CUDA/model thì tự tắt cho cả lần chạy, cũng ra `null`. |
| `flags` | xem từng cờ ở dưới | | |

#### Các cờ (`flags`)

| Cờ | Đo bằng gì | Hằng số | Hậu quả | Sai khi nào |
|---|---|---|---|---|
| `black` | ffmpeg `blackdetect` trên proxy, đã cắt viền, thu về 320 px (`quality.detect`); `coverage` ≥ `black_cover` | `d=0.2`, `pix_th=0.10`, ngưỡng tỉ lệ khung mặc định của ffmpeg (0,98); `black_cover` 0,5 | **Loại shot** | Cảnh đêm hoặc phòng tối thật có thể bị coi là đen và loại nhầm [SUY]. |
| `frozen` | ffmpeg `freezedetect` | `n=-60dB`, `d=1`; `frozen_cover` 0,5 | **Loại shot** | Cảnh tĩnh quay chân máy (phòng trống, sản phẩm đứng yên): proxy ultrafast crf 20 thu nhỏ về 320 px làm mờ nhiễu cảm biến, nên dễ lọt dưới −60 dB hơn bản gốc. Hướng sai: **loại nhầm** shot tốt [SUY, chưa gặp trên dữ liệu thật]. |
| `silent` | ffmpeg `silencedetect`; tệp không có âm thanh thì cả tệp là im lặng | `silence_db` −50; `d=0.5`; `silent_cover` 0,9 | Chỉ để tham khảo | Tệp không có âm thanh: shot nào cũng mang cờ `silent`, nhưng ghi chú "không có tiếng" bị ẩn đi (`indexer.py:284`). |
| `blurry` | `quality.blur_verdicts` trên `sharpness` | tuyệt đối < 35; hoặc < 0,25 × trung vị của các shot không đen **khác** trong cùng tệp, khi có ≥ 2 shot như thế | Chỉ để tham khảo (không loại); prompt dặn "chỉ dùng khi không còn gì khác" | Với 4K, ngưỡng tuyệt đối 35 gần như không bao giờ chạm ([ĐO] thấp nhất 94). Luật tương đối cần ≥ 3 shot trong một tệp, mà 10/15 tệp chỉ có 1 shot, nên **thực tế không có luật mờ nào chạy** trên các tệp một shot [ĐO+MÃ]. |
| `caption_failed` | model không trả lời hợp lệ sau 3 lần | — | Shot vẫn dùng được, caption là `(no caption)` trong prompt | — |

### 2.3 Bảng ngưỡng và hằng số (đọc một lượt)

| Nhóm | Hằng số | Giá trị | Ở đâu | Đổi được trong cấu hình? |
|---|---|---|---|---|
| Proxy phân tích | `PROXY_WIDTH` | 640 px | `proxy.py` | không |
| | `MIN_LONG_SIDE` | 1280 px (lớn hơn mới làm proxy) | `proxy.py` | không |
| | mã hoá | libx264 ultrafast, crf 20, `-g 30`, âm thanh copy | `proxy._cmd` | không |
| | giải mã GPU | NVDEC khi có NVIDIA và ffmpeg có cuda | `proxy.use_nvdec` | `indexing.hwaccel` (toml) |
| Viền đen | cropdetect | `fps=2`, `limit=24`, `round=2`, `reset=0` (hợp của cả tệp) | `crop.detect_crop` | không |
| | bỏ qua viền khi | vùng hình > 95 % khung, hoặc một cạnh < 20 % | `crop.detect_crop` | không |
| Cắt cảnh | `threshold` | 27,0 | `config.DEFAULTS.shots` | `shots.threshold` (toml) |
| | `min_scene_len` | 15 khung | `config.DEFAULTS.shots` | `shots.min_scene_len` (toml) |
| | khung phân tích | 320 px rộng (`ANALYSIS_WIDTH`) | `frames.py` | không |
| Chuyển động | `SAMPLE_FPS` | 6 mẫu/s → bước `round(fps/6)` | `frames.py` | không |
| | motion | `1 − exp(−d/10)` | `frames.motion_level` | không |
| Camera (mỗi mẫu) | lưới | 3x3 (`GRID`) | `frames.py` | không |
| | ô phẳng | std < 3 ở cả hai khung thì bỏ | `_tile_fit` | không |
| | phản hồi phase correlation | < 0,1 thì bỏ | `_tile_fit` | không |
| | tối thiểu | 4 ô có thông tin | `_tile_fit` | không |
| | dung sai | `max(0.004, 0.35 × |t|)` | `_tile_fit` | không |
| | đồng thuận | ≥ 70 % số ô trong dung sai | `_tile_fit` | không |
| Camera (mỗi shot) | ít mẫu | < 2 mẫu → `static` | `camera_movement` | không |
| | ít mẫu đồng thuận | < 50 % → `static` | `camera_movement` | không |
| | `zoom` | tốc độ tỉ lệ > 0,02/s và nhất quán | `camera_movement` | không |
| | `pan` | tốc độ ngang > 0,03 khung/s, ≥ 1,5 × dọc, nhất quán | `camera_movement` | không |
| | `tilt` | tốc độ dọc > 0,03, ≥ 1,5 × ngang, nhất quán | `camera_movement` | không |
| | `handheld` | trung bình độ dời mỗi mẫu > 0,004 | `camera_movement` | không |
| | nhất quán | ≥ max(2, 40 %) mẫu có |giá trị| > 0,001 và |trung bình dấu| ≥ 0,6 | `camera_movement` | không |
| Keyframe | `second_frame_after` | 8,0 s | `config.DEFAULTS.keyframes` | toml |
| | `max_side` | 768 px | `config.DEFAULTS.keyframes` | toml |
| Contact sheet | ô | 400x400 px, 3x3, đệm 4 px | `vision/contact_sheet.py` | không |
| Mô tả | thử lại | 2 lần | `vision.max_retries` | toml |
| | song song | 3 sheet | `vision.concurrency` | toml |
| | timeout claude | 300 s | `vision.claude.timeout` | toml |
| Độ nét | thu ảnh | 480 px rộng, ô nét nhất trong 3x3 | `quality.sharpness` | không |
| | `blur_threshold` | 35 | `config.DEFAULTS.quality` | toml |
| | `blur_relative` | 0,25 | `config.DEFAULTS.quality` | toml |
| | `blur_relative_min_others` | 2 | `config.DEFAULTS.quality` | toml |
| Đen | blackdetect | `d=0.2`, `pix_th=0.10` | `quality.detect` | không |
| | `black_cover` | 0,5 | `config.DEFAULTS.quality` | toml |
| Đứng hình | freezedetect | `n=-60dB`, `d=1` | `quality.detect` | không |
| | `frozen_cover` | 0,5 | `config.DEFAULTS.quality` | toml |
| Im lặng | `silence_db` | −50 dB, `d=0.5` | `config.DEFAULTS.quality` | toml (dB) |
| | `silent_cover` | 0,9 | `config.DEFAULTS.quality` | toml |
| Khung trống | `is_blank` | std < 3 và mean < 30 | `quality.is_blank` | không |
| Lời nói | `whisper.model` | `off` | `config.DEFAULTS.whisper` | toml, hoặc config.yaml `whisper:` (chỉ với run/watch, xem mục 5) |
| | `min_speech_seconds` | 0,5 s | `config.DEFAULTS.whisper` | toml |
| Đỉnh âm lượng | hop / ngưỡng / khoảng cách / số đỉnh | 0,05 s / 0,3 / 1 s / 8 | `audio.peak_times` | không |
| Nhạc (thư mục music/) | sample rate, bước năng lượng | 22050 Hz, 0,1 s; nhịp do `librosa.beat.beat_track` | `music.py` | không |

### 2.4 Đầu ra của khối lập chỉ mục được dùng thế nào

Đây là bằng chứng cho mục 3.

| Trường | Planner thấy (`build_prompt`) | Có quy tắc trong mã dùng nó? |
|---|---|---|
| `sharpness` + hạng `rank i/N` | có | **có, quy tắc 2 của prompt**: "When two options are similar, prefer the SHARPER shot (higher sharpness / better rank)". Đây là quy tắc định lượng **duy nhất** về chọn shot. |
| `motion` | có (2 chữ số) | không |
| `camera` | có | không |
| `shot_size` | có | không |
| `caption` | có | không (model tự so caption với nhịp kịch bản) |
| `flags` | có; shot black/frozen hiện `UNUSABLE` | `validate_plan` loại clip chạm shot black/frozen |
| `transcript` | có, từng đoạn | không |
| `orientation`, `width`x`height` | có, ở dòng FILE | quy tắc 2: "prefer shots whose orientation matches the target" |
| `subjects` | **không** | — |
| `keyframes` (thời điểm) | **không** | — |
| `audio.peak_times` | **không** | — |

---

## 3. Những chỗ đã biết là yếu

Mỗi điểm ghi kèm bằng chứng. Ba điểm đầu là những điểm bạn đã biết, kèm số đo xác nhận.

1. **Chọn shot gần như chỉ dựa vào sharpness.** Sharpness là con số định lượng duy nhất mà prompt
   bảo model ưu tiên, và có hẳn cột hạng (`rank 3/28`) [MÃ `planner.py:127-143, 219`]. Cái đo được
   lại không phải độ nét của đoạn được dùng: đó là ô có kết cấu nhiều nhất của 1–2 khung (mục 2.2).
   README ghi một lần thử 17 clip mà kế hoạch dùng đúng 5 shot nét nhất.
2. **Motion bão hoà.** Trên 4K: 0,82–1,00, trung vị 0,935 [ĐO]. Nguyên nhân là thang `d/10` cộng
   khoảng cách 1/6 s giữa hai mẫu (mục 2.2). Ngoài in ra prompt thì không ai dùng giá trị này.
3. **Clip quay dọc không có thẻ xoay bị đoán sai chiều.** 15/15 clip Sony bị ghi `horizontal`
   [ĐO]. Hậu quả dây chuyền:
   - caption và `shot_size` do model đoán trên hình nằm nghiêng;
   - planner được bảo ưu tiên shot cùng chiều với khung dọc (quy tắc 2), nên coi footage là ngang;
   - builder phóng 3,16 lần để lấp khung 9:16 (`crop.fill_scale`) rồi cắt giữa một hình đang nằm
     nghiêng, bỏ mất 68 % hình, trong khi thực tế hình chỉ cần xoay. Hàm `crop.cropped_away` tính được
     con số này nhưng không chỗ nào gọi nó, nên người dùng không được báo.

   Không có bước nào dò chiều từ nội dung ảnh.
4. **Một tệp máy ảnh thường thành một shot dài, nhưng mọi thông tin chỉ lấy từ 1–2 khoảnh khắc.**
   10/15 tệp có đúng 1 shot, dài nhất 47,6 s [ĐO]. Planner được phép chọn in/out bất kỳ trong shot
   (quy tắc 1). Nó chọn mà không biết đoạn đó có gì: caption, `shot_size` và `sharpness` có thể
   nói về giây 16 và 32 trong khi clip lấy giây 3–6.
5. **Lỗi đo camera chép thẳng vào caption.** Prompt mô tả ảnh đưa nhãn camera đã đo và cấm model
   tự suy ra chuyển động [MÃ `captioner.py:63-78`]. Model không thể sửa nhãn sai, và câu caption
   lặp lại nhãn đó (28/28 caption [ĐO]).
6. **`camera` thiên về `static`.** Mẫu không đồng thuận được tính là máy đứng yên; dưới 50 % mẫu
   đồng thuận thì cả shot là `static`; `tracking` không bao giờ xuất hiện. [ĐO]: 17/28 `static`,
   trong khi buổi quay là máy cầm tay trong phòng gym.
7. **Caption nhìn ảnh rất nhỏ.** Keyframe 768 px được thu vào ô 400 px; khung ngang 4K còn khoảng
   400x225 [MÃ].
8. **Luật mờ gần như không chạy với tệp một shot.** Luật tương đối cần ≥ 2 shot khác trong cùng
   tệp; luật tuyệt đối 35 thấp hơn mọi giá trị 4K đo được (thấp nhất 94) [ĐO+MÃ]. Hệ quả: một clip
   một shot bị mờ toàn bộ sẽ không bao giờ mang cờ `blurry`.
9. **Sharpness của shot zoom/lia bị thấp oan.** Keyframe rơi vào lúc ống kính đang chuyển động
   (C0149 `zoom`: 94, so với trung vị khoảng 1256) [ĐO]. Hạng thấp làm shot ít được chọn dù phần
   còn lại có thể nét.
10. **Có thể loại nhầm vì `frozen`.** `freezedetect −60 dB` đo trên proxy đã nén mạnh (ultrafast,
    crf 20) rồi thu về 320 px. Cảnh tĩnh quay chân máy có nguy cơ bị coi là đứng hình, và `frozen`
    là cờ **loại** shot [SUY, chưa kiểm]. Tương tự với `black` cho cảnh rất tối.
11. **Kế hoạch không ép "clip nằm trong một shot".** Quy tắc 1 của prompt yêu cầu điều này, nhưng
    `validate_plan` chỉ kiểm: nằm trong độ dài nguồn, không chạm shot black/frozen, không trùng
    đoạn nguồn [MÃ `validate.py:70-100`]. Trường `shot` trong clip không được đối chiếu với in/out.
    Một clip có thể vắt qua điểm cắt.
12. **Planner đọc toàn bộ thư viện mỗi lần.** Mọi shot của mọi tệp khớp footage đều vào một prompt
    [MÃ `build_prompt`]. Prompt dài ra theo thư viện; chưa có lọc hay tóm tắt.
13. **Ba trường được tính nhưng không dùng**: `subjects` (tốn token khi mô tả), `audio.peak_times`
    và `keyframes`. Hai trường `has_music` và `bpm` của video thì luôn `null`. Hàm
    `crop.cropped_away` không ai gọi [MÃ].
14. **Cache chỉ mục không biết cấu hình đã đổi.** Khoá chỉ là sha256 của tệp. Chỉ mục chỉ bị làm
    lại khi JSON hỏng hoặc sai schema [MÃ `cache.Cache.get`]. Đổi `threshold`, ngưỡng mờ, model mô
    tả hay **bật Whisper** đều không làm lại chỉ mục cũ: shot cũ giữ `transcript: null` mãi.
15. **`python -m videoauto.index` bỏ qua mục `whisper:` của config.yaml.** Chỉ run/watch gộp mục đó
    (`speech.merge_whisper` trong `run_pipeline`); `index.main` chỉ đọc `videoauto.toml` [MÃ].
16. **Trùng tên khác nội dung.** `load_material` chỉ dùng chỉ mục đầu tiên theo thứ tự tên tệp
    JSON (cảnh báo có ghi). Builder tìm tệp nguồn theo **tên** (`rglob(name)`) rồi mới kiểm sha256
    [MÃ].
17. **VFR**: fps trung bình dùng làm fps cố định khi phân tích và khi đổi khung sang giây [MÃ];
    mốc cắt có thể lệch [SUY].
18. **Timing của đường dựng cũ (không proxy) trễ một khung.** OpenChatCut tự mã hoá lại bản gốc và
    khung đầu của bản đó bắt đầu trễ (đã đo ngày 2026-12-01, `render_proxy.py`). Đường proxy đã
    khớp đúng khung nguồn.

---

## 4. Vòng đời của cache

| # | Cache | Ở đâu | Khoá | Bị coi là cũ khi | Tự dọn? | Kích thước đo ngày 2026-12-01 |
|---|---|---|---|---|---|---|
| 1 | **Chỉ mục video** | `<idx>/<sha256>.json`; `<idx>` là `<output>/.index/` (watch), `<out>/index/` (run) hoặc `--out` (index) | sha256 nội dung tệp | JSON hỏng, hoặc không khớp schema hiện tại (`SCHEMA_VERSION` = 2). **Không** khi đổi cấu hình hay đổi model | Không. Chỉ `python -m videoauto.index --prune` (hỏi trước, từ chối khi thư mục footage vắng hoặc không có video). Chỉ mục "mồ côi" được planner bỏ qua và tóm trong một dòng | `output/.index`: 15 tệp. Gốc repo còn `.index/` với 2 chỉ mục schema 1: cũ, bị bỏ qua, không ai dọn |
| 2 | **Keyframe** | `<idx>/frames/<sha>/sNN_k.jpg` | sha256 + id shot | Không bao giờ (chỉ ghi khi lập chỉ mục lại) | Chỉ `--prune` cùng chỉ mục của nó. Sau khi lập chỉ mục xong, **không đường nào đọc lại** trừ `--calibrate-blur` | `output/.index/frames`: 2,1 MB |
| 3 | **Memo băm** `hashes.memo` | `<idx>/hashes.memo`; `<idx>/audio/hashes.memo` | đường dẫn tuyệt đối (normcase) → (kích thước, mtime_ns, sha) | Kích thước hoặc mtime đổi thì băm lại | **Không bao giờ** xoá mục nào: tệp đã xoá hay đổi tên vẫn nằm trong memo. Memo là dict toàn cục của tiến trình, nên mỗi lần lưu ghi **mọi** mục đang có, kể cả mục của thư mục kia (memo âm thanh chứa cả mục video và ngược lại) [MÃ `cache.save_hash_memo`] | nhỏ |
| 4 | **Bản chuẩn hoá** (thẻ xoay) | `<idx>/normalized/<sha>.mp4` | sha256 tệp gốc | Mất tệp thì builder tạo lại (`builder._check_media`) | Chỉ `--prune` | Hiện không có (không clip nào có thẻ xoay) |
| 5 | **Chỉ mục âm thanh** | `<idx>/audio/<sha>.json` | sha256 + `INDEX_VERSION` | Phiên bản khác | Không; `--prune` không đụng tới | — |
| 6 | **Proxy phân tích** | `%TEMP%/videoauto_*/<tên>.proxy.mkv` | — | — | **Có**: xoá ngay sau khi phân tích tệp đó; cả thư mục tạm xoá cuối lần chạy | 0 |
| 7 | **Contact sheet** | `%TEMP%/videoauto_*/sheet_NNN.jpg` | — | — | **Có**, cuối lần chạy | 0 |
| 8 | **Proxy render** | `<data_dir>/render-proxy/<sha>-<fps>-<a>-<b>-<WxH>[c]-v2.mp4` | sha256 gốc + khoảng khung + kích thước + kiểu cắt + phiên bản công thức (`VERSION` = 2) | Khác bất kỳ phần nào của khoá; tệp v1 sẽ không bao giờ được dùng lại | **Có**: mỗi lần dựng (`render_proxy.prune`), xoá tệp không được dùng trong 30 ngày (mtime, được `os.utime` cập nhật mỗi lần dùng). Tệp v1 còn sót cũng bị xoá theo luật 30 ngày | 90 MB |
| 9 | **uploads của OpenChatCut** | `<data_dir>/media/uploads/<uuid>.normalized.mp4` | uuid mới **mỗi lần nhập**, không khoá theo nội dung | — | **Không**. videoauto không đụng tới, OpenChatCut cũng không dọn | **50 GB, 330 tệp**. Phân tích ở dưới bảng |
| 10 | **Kho project OpenChatCut** | `<data_dir>/project-store-v1.sqlite3` | — | — | Không. Mỗi lần dựng thêm một project "videoauto <ngày giờ>" | 8,3 MB, 133 khoá |
| 11 | **Thời gian render** | `<data_dir>/render-times.json`, `<data_dir>/render-model.json` | mã máy (tên máy, số luồng, GB RAM) | Máy khác thì bỏ qua | Giữ 20 dòng gần nhất | nhỏ |
| 12 | **catalogue.json** | gốc repo (`catalogue:` trong config.yaml) | vân tay của OpenChatCut (git HEAD + kết quả kiểm font) | Vân tay khác | Tự tạo lại ở bước kiểm tra môi trường | — |
| 13 | **Bundle Remotion** (`render_cache.py`) | `<data_dir>/remotion-bundle/<commit>` | commit OpenChatCut | — | Có mã nhưng **chưa nối vào builder**: không được tạo | 0 |

**uploads 50 GB** [ĐO]. 330 tệp `.normalized.mp4`, gom theo giờ ghi thành từng cụm 15 tệp, đúng
bằng số tệp trong thư mục footage. Nguyên nhân: mỗi `import_folder` chép và mã hoá lại **toàn bộ**
thư mục, kể cả clip kế hoạch không dùng. Mỗi lần dựng theo đường cũ thêm khoảng 2,4 GB. Đường proxy
nhập từng proxy bằng `import_asset` và không thêm tệp `.normalized.mp4` nào. Mình chưa đọc mã
OpenChatCut để biết nó tham chiếu proxy tại chỗ hay chép sang chỗ khác. Nếu tham chiếu tại chỗ,
việc dọn proxy sau 30 ngày sẽ làm hỏng project OpenChatCut cũ tham chiếu tới nó. Các project đó
vốn dùng một lần, nhưng nên kiểm trước khi coi là an toàn.

---

## 5. Chỗ README nói khác mã (lệch)

| # | README nói | Mã làm | Mức |
|---|---|---|---|
| 1 | "How it works": "**M1 index** (`videoauto/index.py`): ffprobe metadata; PySceneDetect…" | `index.py` chỉ là CLI; phân tích nằm ở `indexer.py` (gọi `frames`, `quality`, `keyframes`, `proxy`, `normalize`, `speech`, `vision/*`) | nhẹ, sai chỗ trỏ |
| 2 | "Footage is hashed once… An unchanged library costs no hashing on later builds, also after a restart" | Đúng với run và watch (Indexer nạp memo trong cùng tiến trình). **Sai** với `python -m videoauto.plan` và `python -m videoauto.build` chạy riêng: không nạp `hashes.memo`, nên `load_material` và `_check_media` băm lại mọi tệp footage trùng tên mỗi lần | lệch |
| 3 | Mục cấu hình `whisper:` trong config.yaml ("speech recognition in the clips") | Chỉ run/watch đọc mục này; `python -m videoauto.index` thì không | lệch |
| 4 | "A clip **with** a rotation tag… is handled" | Đúng. Nhưng thẻ `tags.rotate` (nếu có) ghi đè thẻ trong side data mà README không nhắc; không ảnh hưởng gì khi hai thẻ trùng nhau | không lệch, chỉ ghi chú |
| 5 | Bảng kết quả của `run`: "`index/frames/` the keyframes the captions were made from" | Đúng, nhưng không có lệnh nào dọn chúng ngoài `--prune` | không lệch |
| 6 | Số đo cũ "importing 2.3 GB into OpenChatCut and the render take most" (mục run) | Đường mặc định giờ là proxy render: không còn nhập cả thư mục | lỗi thời (mục Render speed mới đã ghi số mới) |
| 7 | "M2 plan: … in/out against the source, no overlaps, transitions only on cuts" | Đúng như mã. README **không** hứa "clip nằm trong một shot", nhưng prompt yêu cầu mà mã không kiểm (mục 3, điểm 11) | không lệch, ghi chú |
| 8 | Thư mục làm việc của watcher: "`.index/` the index cache shared by every build" | Đúng với watch. `run` dùng `<out>/index/`, một cache khác | không lệch, ghi chú (hai cache) |

Các ngưỡng README nêu đều khớp `config.DEFAULTS` và mã:

- mờ: "< 35, or < 25 % of the median of the same file's other shots";
- 2 keyframe khi shot dài hơn 8 s;
- 9 keyframe mỗi lượt gọi model;
- proxy 640 px cho nguồn trên 1280 px;
- `vision.concurrency` mặc định 3.
