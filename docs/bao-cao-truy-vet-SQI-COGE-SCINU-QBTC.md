# BÁO CÁO TRUY VẾT ON-CHAIN: SQI · COGE · SCINU · QBTC

Ngày lập: 08/12/2026. Đầu vào: danh sách ví “Danh_sach_vi_onchain_SQI_COGE_SCINU_QBTC.docx” (08/12/2026). Nguồn dữ liệu: giao dịch gốc đọc trực tiếp qua Helius RPC (getSignaturesForAddress, getTransaction, getAccountInfo), 3.271 lượt gọi; mọi kết luận kèm chữ ký giao dịch đầy đủ. Môi trường: development (KOL-Radar, nhánh claude/wallet-trace); production không đổi.

## I. KẾT LUẬN CHÍNH

- Cả 4 coin đã xác minh bằng giao dịch tạo gốc: ví deployer trong danh sách là ví trả phí và ký giao dịch tạo; mint authority và freeze authority đã thu hồi (null); cả 4 mint dùng chương trình Token-2022.
- Ví 4Yy3x… (P0) là BOT SNIPER: mua SCINU sau 2 slot và SQI sau 1 slot kể từ giao dịch tạo; mọi đối tác trong 164 giao dịch đã đọc là bonding curve (tài khoản chương trình). Không thấy chuyển SOL/token nào với 4 deployer. Trùng SQI và SCINU không đủ làm bằng chứng liên quan tới deployer.
- Deployer COGE chuyển token COGE cho 20 ví trong 6 phút sau khi tạo coin; cả 20 ví nằm trong CREATOR_GROUP của Early Smart Money (cụm creator CHUCHU). Deployer SCINU chuyển 16 SOL cho creator CHUCHU. → COGE, SCINU và CHUCHU nối với cùng một nhóm phát hành bằng giao dịch trực tiếp.
- Deployer COGE và deployer SCINU có cùng một mẫu rút tiền ~1 giờ sau khi ra mắt: một giao dịch gửi về CÙNG một địa chỉ nạp Binance (21wG4F…, nhãn deposit của một tài khoản) và trả hai ví FudPMe… / JBGUGP… theo tỉ lệ ~9:1. Địa chỉ nạp sàn gắn với một tài khoản khách hàng: dấu hiệu mạnh cùng người vận hành (chưa phải bằng chứng pháp lý về chủ sở hữu).
- Khoản ~140 SOL BCRLLq… → deployer COGE được xác minh: 139,99933526 SOL, 6 phút trước khi tạo COGE.
- QBTC: deployer ZXez… là ví tạo coin hàng loạt (19.419 giao dịch). Khoản 0,19243928 SOL đầu tiên ZXez… nhận đến từ 4sWS… qua một tài khoản WSOL tạm do 55xY… ký (tạo rồi đóng trong cùng giao dịch) – khớp cả hai dòng của tài liệu (4sWS… ‘cấp ~0,1924 SOL’, 55xY… ‘nguồn funding’). Cùng ngày ZXez… chuyển 174,65 SOL về 4sWS… → dòng tiền hai chiều giữa hai ví.
- Tầng 2: 6tck…LoDQ (‘nguồn cấp vốn SCINU’) là ví nóng cỡ sàn (31.716 SOL): deployer COGE nạp 90 SOL và DMniCJ… (nguồn vốn bot 4Yy3x…) nạp 123,3 SOL vào sàn này qua các địa chỉ nạp KHÁC NHAU; deployer SCINU nhận 27,24 SOL rút từ sàn qua CDUCN52…. Đây là điểm hội tụ qua sàn, không phải bằng chứng cùng chủ.
- Tầng 2: DjoDYT… cấp 91,04 SOL cho deployer QBTC 1 giây trước khi tạo coin và nhận lại 1.300 SOL 2 phút sau: liên kết trực tiếp mạnh nhất của QBTC; DjoDYT… rất bận, chưa phân định ví vận hành hay dịch vụ.
- Nhánh CTk: 3 khoản chuyển trong báo cáo cũ khớp đúng tới lamport; khoản 0,00001 SOL từ CuCAZh… là mẫu ĐẦU ĐỘC ĐỊA CHỈ (address poisoning: địa chỉ giả cùng đầu ‘CuCA’ và đuôi ‘eMfy’ với ví thật CuCApc…), không phải nguồn vốn.

## II. XÁC MINH COIN

| Coin | Mint | Chữ ký giao dịch tạo | Slot · thời điểm (UTC) | Ví trả phí = ký | Deployer mua lúc tạo | Kết quả |
|---|---|---|---|---|---|---|
| SQI | 9NrYqxtu8iunrtYABoKnYvqX3zxKziVrkBquCmm8pump | 3TabTEwS2RTZ8a7v6WcZyQh8az815ukUZd6wzewFTPb5Qc5vA3JvVdQtu1iTC9uGxZC1dc1HiUMKK9iR4VqPZydU | 477057041 · 03/12/2026 17:36:39 | 5ajxRU…6KKW | 0,940 SOL | KHỚP deployer trong danh sách · RAW_RPC_VERIFIED |
| COGE | BRf3SXRk8BdXmBZDJfKyEhbYmqBVf8843ctEMcD4pump | 2nTme2iFToyNVYKPNNiyMdvxjvvjmxwhCSMXrM8iUnrTtNEZkDBL7sp9SJ87Y6zQvMXd24552zW1wYWqN6UkpQhN | 470222164 · 16/11/2026 17:52:17 | HceTsP…ew8x | 86,047 SOL | KHỚP deployer trong danh sách · RAW_RPC_VERIFIED |
| SCINU | GHWEB3FsfqDbNBt9QxVU7kXkUh1cX7kFk5NVDkgApump | 5rFMBfETtRDiu4BQTJ7uTC2Cnezw1zxwpHLkowxsDM7CdyFFwWWWJkJSwQoRqoUvB58xo8Zo47C7VrQzrJr6ij11 | 472997795 · 23/11/2026 15:46:10 | 951e3t…DP6W | 2,979 SOL | KHỚP deployer trong danh sách · RAW_RPC_VERIFIED |
| QBTC | HuY8cSA6utZPU3LobnnbHyJFqcRSQpB5nJVoYTyRpump | 5PcfywAJ82bfcUkeNBZz1F27n6QqfnFfQZLW3MEgSi7WvKfNYBMzCMb2wLT1RUTVj1pcktSUGbR3YhBxWaS3srX9 | 477627640 · 05/12/2026 03:35:56 | ZXezTa…se5p | 86,045 SOL | KHỚP deployer trong danh sách · RAW_RPC_VERIFIED |

Mint authority / freeze authority (getAccountInfo, 08/12/2026): null ở cả 4 mint; chương trình TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb (Token-2022); 6 chữ số thập phân. QBTC: chữ ký tạo trong tài liệu (5PcfywAJ…) đúng là giao dịch tạo mint HuY8cSA…; trạng thái mint chuyển từ ‘ứng viên’ thành ĐÃ XÁC MINH. Số dư SOL của deployer giảm 86,075499847 SOL trong giao dịch này (gồm lệnh mua, phí, tiền thuê tài khoản); tài liệu nêu ~86,067926047. Coin thứ năm: chưa có mint, không tự điền.

## III. P0 – VÍ 4Yy3xBZnJfhkmFAcV6hgdjWgkkc9oCoWEtcUiXNq5AeY

Lịch sử chữ ký: 25.490 chữ ký, 26 trang, phủ đủ đến giao dịch đầu tiên (coverage full); từ 21/09/2026 15:34:30 đến 08/12/2026 12:38:12 UTC. Không có giao dịch nào trước 01/08/2026.

Nguồn vốn ban đầu: 5,0000 SOL từ DMniCJ6AMuqhbvhAJbYLtUNiXEq58FXTViHxCg2tAhcH lúc 21/09/2026 15:34:30 UTC, chữ ký 4SDLUof2RABDz8QmDsv4SWcAcsztWo4T4aLdtk1F7vnAWSDZCJfmBuQkGhXSWBN3qEFpfNpAH5gFDwDRBJFFkU3j (giao dịch đầu tiên của ví). Ví nguồn này chưa có trong dữ liệu hệ thống.

| Coin | Lệnh | Thời điểm (UTC) | Slot | SOL | Token | Chữ ký |
|---|---|---|---|---|---|---|
| SCINU | BUY | 23/11/2026 15:46:10 | 472997797 (tạo + 2 slot) | 0,698 | 16.159.559 | 3Azv7NvXtEUYkoAt1omv75Zf3mynZ8LLqXgv7JCGRq275VB9H9GzPWoQgx6utxXAYgt9qbZWZs3CSpvoppi3Kuke |
| SCINU | SELL | 23/11/2026 15:51:45 | 472999349 | 0,653 | 16.159.559 | 4oQE8JkZKXaaHtg3qcbDfLgexWmjo1fjCMy7WapR2uppmNjhvQXaWh39UpAk5NN5EA5RponnbvFWJSVTe69btrL5 |
| SQI | BUY | 03/12/2026 17:36:39 | 477057042 (tạo + 1 slot) | 0,733 | 18.400.877 | 4yNR56c4wRuYVEFBuStX4Be7N1xSGyu57iJ9HHxjcjJHm2o5taUa312VuDJUFs26pgBQJ8ZFVKzCzs7aQ7BxRp9r |
| SQI | SELL | 03/12/2026 17:41:09 | 477058301 | 5,564 | 18.400.877 | 2XjDBVWnRpdAbVYJJhPWEjbybzmLhHgKQTKZH1VZwQA1uvKvcrpDcXManLHf2QwPgjHTNXEDomvS7BnYJhSoeHTb |

Kết quả: SQI mua 0,733 → bán 5,564 SOL sau 4,5 phút; SCINU mua 0,698 → bán 0,653 SOL sau 5,6 phút (SOL định giá theo phía pool, chưa trừ phí). Cửa sổ 40 giao dịch trước lần mua đầu và sau lần bán cuối của mỗi coin: không có khoản SOL ≥ 0,05 nào từ / tới ví người; toàn bộ là lệnh mua bán với bonding curve (0,75–0,97 SOL/lệnh). Ví ký và trả phí cho chính mình; lệnh mua nằm ở slot sau giao dịch tạo, không cùng giao dịch hay cùng bundle với deployer.

## IV. P1 – DEPLOYER: NGUỒN VỐN TRƯỚC KHI TẠO VÀ DÒNG TIỀN SAU KHI RA MẮT

| Coin | Deployer | Chữ ký | Độ phủ | Khoảng thời gian (UTC) | Cách đọc |
|---|---|---|---|---|---|
| SQI | 5ajxRUwJV3ATJSXjQ43xjyqiZekUwovBfz5upx426KKW | 53 | full | 03/12/2026 17:31:23 → 06/12/2026 01:24:36 | toàn bộ |
| COGE | HceTsPi84Q6Rv6fbJrFQRt4kAiKtiYfbs92oBs6Wew8x | 166 | full | 16/11/2026 17:46:09 → 27/11/2026 13:38:07 | toàn bộ |
| SCINU | 951e3tf9bNCuY2nrN54fq3BPEZC2ejc8DWQ1iwqFDP6W | 53 | full | 23/11/2026 15:15:55 → 26/11/2026 15:26:12 | toàn bộ |
| QBTC | ZXezTa6K1KEtbZwodqu6ScPWraVVdu1Y1AjotR5se5p | 19.419 | full | 29/10/2026 16:22:12 → 08/12/2026 01:16:31 | có mục tiêu (token + cửa sổ + giao dịch đầu) |

| Coin | Nguồn vốn trước khi tạo | Số tiền | UTC | Chữ ký | Ghi chú |
|---|---|---|---|---|---|
| COGE | BCRLLqJGtLbp1RBuj3wyT1jzSLXXsZ6PjEe7QqHpSmWP → deployer | 139,99933526 SOL | 16/11/2026 17:46:09 | 5vdVY32ssYP8UokoWs56kVyf9RAYZ29yHFCbHaXU6rAEQ1UDBokYdzegxboRHUHZoD4VCMicUSB7xHRdDushUzcP | 6 phút trước khi tạo COGE |
| SCINU | CDUCN52Dg3AcJFBSqRLqGkzScxUccpAyvrts5tr86B1m → deployer | 27,2357 SOL | 23/11/2026 15:15:55 | 4ScYXFPDjR3ueMKQZx6QWPrbQVc2CNdSmhV2tqxzDu6F5QzzrtZ75kJxPpD1SiSuPVHoftSM79rDTWQ5Cp5oV7rQ | 30 phút trước khi tạo SCINU |
| SQI | 33xySduMwuTiEabjE4JTKsnE6gGrmuL9H4GKyTeq1qdf → deployer | 1,0 SOL | 03/12/2026 17:31:23 | 3hnv8YDr2Bi4Fu8Y1AEvMigdzswoBCwmHhMTbiVjF15Bdvc98ikSj1cWVy5rMj8sCqNDnHmZRj737kXvspBnwFu | 5 phút trước khi tạo SQI |
| QBTC | 4sWSFGcgUAkaZQxSGMCXQsZnjLPtmRvrbntUHkfQ7VgL → ZXez… qua tài khoản WSOL tạm của 55xY12jL… (tạo rồi đóng trong cùng giao dịch) | 0,19243928 SOL | 29/10/2026 16:22:15 | 2MGwKky5EGd6Ykp4yKpiRckedEueDsCLRewLSQ1o1TSewWZACGBRR1btmVdSWYmayFyjqyz74ZF8nu39fTdtFuQT | giao dịch nhận tiền đầu tiên của ZXez…; 4sWS… cấp tiền và trả phí, 55xY… ký với tư cách chủ tài khoản tạm |

Dòng tiền ra sau khi ra mắt (≥ 0,5 SOL, tới ví người):

| Coin | Ví nhận | Số tiền |
|---|---|---|
| SQI | 6XUrVEseZK… | 137,72 SOL (6 lần) |
| COGE | 5h7FVZe3wV… / FW896Wmc1s… / HnSgbYkJQw… | 90 / 39,62 / 28 SOL |
| COGE | 21wG4F3ZR8… (Binance deposit, một tài khoản) | 13,886 SOL |
| SCINU | 5uGbn3xfFE… (creator CHUCHU, CREATOR_GROUP) | 16 SOL |
| SCINU | 21wG4F3ZR8… (cùng địa chỉ nạp Binance) | 13,423 SOL |
| QBTC | DjoDYTgjHn… | 197,13 SOL (2 lần) |
| QBTC (29/10) | 4sWSFGcgUA… | 114,06 + 60,49 + 0,10 SOL |

Deployer COGE phân phối token COGE cho 20 ví (16/11/2026 17:57–18:04 UTC):

| Ví nhận | COGE | UTC | Chữ ký | Nhãn hệ thống |
|---|---|---|---|---|
| F5XZHyuHMht2uAvaH4MF4HX8a444mJs3jGANtbtXKxJc | 19,00 triệu | 16/11/2026 17:57:40 | 5SYEKB3VRQCuLowmbnR8YcXUoEv4nMQubMng2Jc6TLAMgCMznEMLJFuinabH4jHUCeYPy56JEAeHo5UYb5uNMjrW | CREATOR_GROUP, E002 |
| ELSXqWPqoGcqoy21xVbP9YMWn5TAokoS4sD4PdKignTy | 20,00 triệu | 16/11/2026 17:57:55 | 3TtMKeMxuSwgnBnUnV2zAMniB2GaaEpuSvkDKS4pJeomAY4wFUJ2G1t8bzje85uZioMXGMkNbGJqLtwQLoNSvgRX | CREATOR_GROUP, E002 |
| 5QQAUZE8rwTTQw5MdpcmJ7HTVbZRMHDkHcqmu3LP8zEA | 25,47 triệu | 16/11/2026 17:58:10 | 2Vo4B4q94aj3JFANdZr7yuuX4E26QPxW15PJn3eLek6r2GohweT7Co8rTv9bnBLaUQqf7GztmBAabCnsAgV2rkis | CREATOR_GROUP, E002 |
| 6UxuWeV17zWdP1BPaGTRuzHsHtLCv9Xs4AEp4UXfsTvL | 22,47 triệu | 16/11/2026 17:58:33 | 4dEoooNMkswnmE9kcuV9g786xK9MKfJ82se77jMhg4TgRq8jrsBYRhW9svPEahW197VDLFxH8mg4eGwQCpmZ8xim | CREATOR_GROUP, E002 |
| AdnBhcPYCgYkb2xMxgdTuMYmcE7vAPnDVitfuThp5YzA | 20,45 triệu | 16/11/2026 17:59:05 | 478XhqPwA8FyzccNXCprozvFtqsJ45KjkaxJuVvXqQnLaHP9bK3bF5YF7XLo6vh7JGf2gnDfM1b5uvTAd7zWuuH4 | CREATOR_GROUP, E002 |
| 6cY6LqiftkwNKc9sBRjEQx3BYixwS88reCDengVFHXiy | 14,66 triệu | 16/11/2026 17:59:21 | 2DdSYHo8zsErYWzxUBRR8r1XgpEejjYmyRpVpWHqapmKVTqsfSudeFRiiAGbcHEqcsxbpWoufQbJiEZ54GasaLn4 | CREATOR_GROUP, E002 |
| 3Ng9UzXvvwaG42do5ZJYq8qPQZup2pPPxiSiLoYAmUGb | 29,47 triệu | 16/11/2026 17:59:45 | 2tN8akvorLVcAtktKUNFfVJbTR65nwLK4J76bzy1wfW31Me1aoDBvS9ScxtYMR5DUudK12denUQ1WxJxLy1h7d5c | CREATOR_GROUP, E002 |
| 8YNBLKHv8Z1AraifXHbz1fjX7Uj6gFYYWQi8Mqep5qr5 | 18,47 triệu | 16/11/2026 18:00:10 | 3WYA6V7JyEqAQaXUbNR92uW5qxJ15hw9ksZxkTQ5rqsFJpPm4mJidbWp5xHcvcCwuhTKXwuaSMosJFx6EqYDFzha | CREATOR_GROUP, E002 |
| ERyhJcovtrNMmqg1fqdJ99VRoiQivsoG7sG3AmwmBcVG | 18,46 triệu | 16/11/2026 18:00:38 | fYKyY1HFHHqweV8iBbxuCw7zNeT7bAPNGZgVNxsNQ7ChbUXfAasjTuo35cVLeQ7yRBPGvT3JVG21Kujg3ccZLrp | CREATOR_GROUP, E002 |
| Af1XMqUVJn9qKVHX68BaYyYE1eBQXsGSEZqV19WDyZGx | 18,47 triệu | 16/11/2026 18:00:56 | 47ju7M3z2roa9qnycJkeLaV3K8Vv4PXopFV7za78P8H34RZt2ggbZap8hNCgFQ7Nzv1YRVoRThHRdP6tCfexArUB | CREATOR_GROUP, E002 |
| ALeor9vviYg9E6GDnFYaZuv8LwZbFr1UhmsJdAE3RFH6 | 21,65 triệu | 16/11/2026 18:01:15 | 4hwfBGyXwosdr7TGLutjsa7eMQJ99hXrraMnWwMSNypW3uE4Es1kWFNJ3u7EFG52XLA93ECT9oENLzjTabtNa9Gn | CREATOR_GROUP, E002 |
| FGFZYA97Z5mHvQ5ihRFy43buDq5Q7G7YvEXdzTNsYGqF | 22,46 triệu | 16/11/2026 18:01:35 | 2MXrABC8AeezsfYVTFsECgFufRP6HPQmu9ixq9pLXG9bjoeqp7fsyaDmHWx1Yfqgxuko9hx5ASDcz9pSDWPGTeHr | CREATOR_GROUP, E002 |
| EYReCmYcdZ2wxW2dYKrpBH8iw7Zv7ABsZDMi6A7Sq1yX | 19,50 triệu | 16/11/2026 18:01:58 | 5CGWNVNNKPvAkGNjHzYbogjMe3NE9pEEqXx3bDVccbMGANpG4bE11vZdDqbVAEcqH69bhwjbeeUxrtekvgNEfJGW | CREATOR_GROUP, E002 |
| GNC1mTAeRAkH7qJynRnKGMjVJkGVrEbK95kXaJkHZHqu | 15,46 triệu | 16/11/2026 18:02:17 | 5xbt8Rfjaw2wnzTNSV4f64mKNEFM73GJ8Xbk3mB3XEEzQ4Rk23FzE17AuPfSi9AnGWV6EZdg6n4PaEzVvhF8NG5E | CREATOR_GROUP, E002 |
| FtEX9Hnz4UZY2JL26Hg3R2U5kCC2r1x23eVFRh5eDVPn | 14,65 triệu | 16/11/2026 18:02:35 | 5LuQRQu3G2WfeGnZ5jMge4nHHwqCvGyCZhPKeefnQDZEPZxABWv8WnshKV6iRZZXbLKZqtMMZDe4fPEPjWMXxhYf | CREATOR_GROUP, E002 |
| DXcqQhANibKbWvtWfDW489o6mqk8E9zwChcZ13MPJdSA | 13,46 triệu | 16/11/2026 18:02:59 | 3N2SSZGxgGTds6L1Pnr2c27qfDHHbryJVtewvyufg6fBMEuSK9HN6QU4V7bY2UJvxhzi7jY1dpu2qQvRB46btf8U | CREATOR_GROUP, E002 |
| DgyriJNADdN8oxDEDq26a5xjw8MHVuGuBp1u45UEedxr | 16,67 triệu | 16/11/2026 18:03:15 | 4TTHkEoA4zpVNMuFMdGbjorkJtrHQQQcxHFcn2SUrrfh5q9WmUYS24B1nC7UjWVMGFon7kaCEffG7PnE7CspMyPW | CREATOR_GROUP, E002 |
| 2EpFa1KjJP2nbt9GbZNprcxAxsVneSFZZeoFSE6V289d | 21,66 triệu | 16/11/2026 18:03:34 | 59PkdnGYviPbYyFrE9f43wT536TpdNR9rNQhGoXykxPsbbbBpDDiyvjgLABkoDmea8ZeUHDhfSK45Q2Li9v31wta | CREATOR_GROUP, E002 |
| 8tGpxBq8eBZjcMgwc57XP5ceUVbwptdBQeqvzr9tvnJV | 12,46 triệu | 16/11/2026 18:03:53 | 32YH86b4CoUnfTcM2dyfLvoQGfW3PkkWccU88fcYTx84y54eLwrq3qorirvoUcwP8txMhefdck36AUt1VeHbDNkW | CREATOR_GROUP, E002 |
| EkuQwDgidaUXxTP2hEQTSPeZDezhFGmk8etHQZoBWE88 | 428,24 triệu | 16/11/2026 18:04:10 | 5u9CmtUWuoWnQY4wy73ZkY6p1jeBdoJjaxLn2K3J79HDTAxkHZrcyyhCN6W4kNuR8WmywLsBuWLSei9xkiWSvppA | CREATOR_GROUP, E002 |

Mẫu rút tiền giống nhau của deployer COGE và deployer SCINU (mỗi deployer 1 giao dịch, ~1 giờ sau khi ra mắt): COGE SQ4k9Ugy… → 21wG4F… 13,886 · FudPMe… 0,126 · JBGUGP… 0,014 SOL; SCINU 3TprLaFy… → 21wG4F… 13,423 · FudPMe… 0,122 · JBGUGP… 0,0136 SOL.

## V. ĐỐI CHIẾU KHẲNG ĐỊNH TRONG TÀI LIỆU

| Coin / nhánh | Chữ ký trong tài liệu | Nội dung được nêu | Chữ ký đầy đủ | Kết quả |
|---|---|---|---|---|
| COGE | 3Gxo5v… | 24/02/2025 · ví Binance-tagged → 8dPa…; ~0.10503374 SOL | – | INCOMPLETE: chữ ký rút gọn, không có trong giao dịch đã đọc |
| COGE | 4v16o… | 23/11/2026 · nhánh 8pFS… / BhDT…; ~1 SOL | – | INCOMPLETE: chữ ký rút gọn, không có trong giao dịch đã đọc |
| COGE | 5vdVY32… | 16/11/2026 · BCRLLq…SmWP → deployer COGE; ~140 SOL | 5vdVY32ssYP8UokoWs56kVyf9RAYZ29yHFCbHaXU6rAEQ1UDBokYdzegxboRHUHZoD4VCMicUSB7xHRdDushUzcP | XÁC MINH (RAW_RPC_VERIFIED) |
| COGE | tNbDSy… | 25/12/2024 · ví Binance-tagged → BYTN…; ~0.09811511 SOL | – | INCOMPLETE: chữ ký rút gọn, không có trong giao dịch đã đọc |
| CTk | 21UKt… | 20/06/2026 · CuCAZh…EgeMfy → CTk; ~0.000010 SOL | 21UKtH15nxy144ymCYq2Gc5ecyR8q6g46BKbXWLR3q1PD3DLakVMGLm1v4MuoXEBw4A7oNnzDqieyi7MmUt3MKak | XÁC MINH (RAW_RPC_VERIFIED) |
| CTk | 2vPr8B… | 20/06/2026 · 93su…QGx → CTk; ~0.433715573 SOL | 2vPr8BBrxntBbyTfwMb7ogBiAdZQumwAuTnExGzGXm29tsZr4FVNg4a85MKourHmTbQteCa2RWsoQT9F2WGyT3qn | XÁC MINH (RAW_RPC_VERIFIED) |
| CTk | 5X9xt… | 20/06/2026 · CuCApc…DeMfy → CTk; ~119.343448690 SOL | 5X9xt46z8ZGTDPGZ6pdErrT4MJZCwMoLFJYpYzypdT98N1A1JARV5i6ebDz6VS76dwcXbeivkLiuhGoiZLxSAwwa | XÁC MINH (RAW_RPC_VERIFIED) |
| QBTC | 5PcfywAJ82bfcUkeNBZz1F27n6QqfnFfQZLW3MEgSi7WvKfNYBMzCMb2wLT1RUTVj1pcktSUGbR3YhBxWaS3srX9 | 05/12/2026 · create; creator mua ~86.067926047 SOL | 5PcfywAJ82bfcUkeNBZz1F27n6QqfnFfQZLW3MEgSi7WvKfNYBMzCMb2wLT1RUTVj1pcktSUGbR3YhBxWaS3srX9 | XÁC MINH (RAW_RPC_VERIFIED) |

## VI. ĐỊNH DANH RÚT GỌN

| Phạm vi | Định danh | Trạng thái | Địa chỉ đầy đủ | Chữ ký bằng chứng | Ghi chú |
|---|---|---|---|---|---|
| * | 2ojv…HG8S | RESOLVED | 2ojv9BAiHUrvsm9gxDe7fJSzbNZSJcxZvf8dqmWGHG8S |  | khớp duy nhất trong dữ liệu nghiên cứu sẵn có (result.json), chưa đọc giao dịch gốc trong lần này; nhãn: Binance 1 (exchange) |
| * | 5tzF…uAi9 | RESOLVED | 5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9 | 3hS1ErBLJzU6e98D7nHgbHkmktJGwhFVGD9qabPC6ErpEQ6F6jspG9kDTNAFDtZCvJXjcRK8LwcvMX5dq9mNLpCh |  |
| COGE | BCRLLq…SmWP | RESOLVED | BCRLLqJGtLbp1RBuj3wyT1jzSLXXsZ6PjEe7QqHpSmWP | 5vdVY32ssYP8UokoWs56kVyf9RAYZ29yHFCbHaXU6rAEQ1UDBokYdzegxboRHUHZoD4VCMicUSB7xHRdDushUzcP |  |
| COGE | ELSX…gnTy | RESOLVED | ELSXqWPqoGcqoy21xVbP9YMWn5TAokoS4sD4PdKignTy | 3TtMKeMxuSwgnBnUnV2zAMniB2GaaEpuSvkDKS4pJeomAY4wFUJ2G1t8bzje85uZioMXGMkNbGJqLtwQLoNSvgRX |  |
| COGE | F5XZ…KxJc | RESOLVED | F5XZHyuHMht2uAvaH4MF4HX8a444mJs3jGANtbtXKxJc | 5SYEKB3VRQCuLowmbnR8YcXUoEv4nMQubMng2Jc6TLAMgCMznEMLJFuinabH4jHUCeYPy56JEAeHo5UYb5uNMjrW |  |
| CTk | 93su…QGx | RESOLVED | 93suqAYg5vpCULuWGD1A1DUbiZvZfHH7BavXqzN5gQGx | 2vPr8BBrxntBbyTfwMb7ogBiAdZQumwAuTnExGzGXm29tsZr4FVNg4a85MKourHmTbQteCa2RWsoQT9F2WGyT3qn |  |
| CTk | CuCAZh…EgeMfy | RESOLVED | CuCAZhyyznVhby8HW7WzvVgR9TGG9GpYDkBXtnEgeMfy | 21UKtH15nxy144ymCYq2Gc5ecyR8q6g46BKbXWLR3q1PD3DLakVMGLm1v4MuoXEBw4A7oNnzDqieyi7MmUt3MKak |  |
| QBTC | 4sWS…7VgL | RESOLVED | 4sWSFGcgUAkaZQxSGMCXQsZnjLPtmRvrbntUHkfQ7VgL | 2MGwKky5EGd6Ykp4yKpiRckedEueDsCLRewLSQ1o1TSewWZACGBRR1btmVdSWYmayFyjqyz74ZF8nu39fTdtFuQT |  |
| SCINU | 6tck…LoDQ | RESOLVED | 6tckHFBpiJ8YgYN8FUskvtvTpXQZ55g5LHeo1kvELoDQ | 2RAKSR2CRZcS5xSuofPneTqdsNJbcPZYNRKvwEDqstuTrZU8Su9Bgtu9cpGEik3FAorvaNgCD2JNwaMjUcwb7RGn |  |
| COGE | BYTN…isqb | INCOMPLETE | – |  |  |
| COGE | Ahkt…PxTa | INCOMPLETE | – |  |  |
| COGE | 8dPa…fAkg | INCOMPLETE | – |  |  |
| COGE | CKeF…2XTA | INCOMPLETE | – |  |  |
| CTk | 8TX9… | INCOMPLETE | – |  |  |
| SQI | F2Cp…8G6t | INCOMPLETE | – |  |  |
| SQI | 52ps…5CJ3 | INCOMPLETE | – |  |  |

Quy tắc: chỉ khôi phục khi đúng MỘT địa chỉ đã thấy trên chain khớp cả phần đầu và phần cuối; nhiều ứng viên thì giữ INCOMPLETE. 5tzF…uAi9 là hub bận; 2ojv…HG8S là ví nóng ‘Binance 1’ (sàn) – không dùng làm điểm hội tụ chủ sở hữu.

## VII. MINT ỨNG VIÊN (P4)

| Token | Mint | Ví trong danh sách đã giao dịch (từ giao dịch gốc) |
|---|---|---|
| GROKIA | 3cL47ohWa2HApLYKtqPsqkjaxJ6HLvT5Ri1KvWdXpump | không thấy ví trong danh sách giao dịch |
| GTASZN | A4jXnWk1rDRDth6HmDASi45c89n1AguTHivAQPTVpump | không thấy ví trong danh sách giao dịch |
| QCHAN | BsdVq2Ycmk2qAYbazCJ29itaedRxkw6pvSqTTXfKpump | không thấy ví trong danh sách giao dịch |
| MONEY | DeACAbp2GMzapB6Z2K8qdkTZupmNbKc6EZx9bnbCpump | không thấy ví trong danh sách giao dịch |
| LEMON | CuQUeUa6YbSSK52PTaL8eok8c1hrG6qyuyJyovmapump | không thấy ví trong danh sách giao dịch |
| qrBTC | DfXxGVgxPz2gLP4cya65bLNRVC2WSBXsGCeRYYiDpump | không thấy ví trong danh sách giao dịch |
| QI | 9xtn8md2dUVnbweTHaVGAD2TyNUayHDKHugv6H9npump | không thấy ví trong danh sách giao dịch |
| BABYCATE | A3HJQbuBSnh4hbR9QkaJnALrs9opMNoaRsGNmhMi9spY | CTkRmh…SDct RECEIVE ×1 |
| Agency | 7jnMCGsPPwAhK4xxmXEbbNemneGmHmabfCVT1ijwqiyy | CTkRmh…SDct RECEIVE ×3 |
| PUMPCAT | DFQHUegJWE29Xu3BUxPezqi77uyHURRyxJpdtyvLpump | CTkRmh…SDct BUY ×6; CTkRmh…SDct SELL ×1 |

## VIII. TRUY TIẾP 2 TẦNG TỪ CÁC VÍ MỚI LỘ RA

Ví gốc tầng này: DMniCJ6A… (nguồn vốn 4Yy3x…), 6XUrVE… (nhận SOL từ deployer SQI), DjoDYT… (QBTC), 5h7FVZ… (COGE), CDUCN52… (cấp vốn deployer SCINU, người dùng đã xác nhận cho CDUC…6B1m). Mỗi ví đọc toàn bộ nếu ≤ 3.000 chữ ký, ngược lại đọc quanh giao dịch nối; sau đó 8 đối tác SOL lớn nhất (ví người, không phải hub / sàn / tài khoản chương trình, ≥ 1 SOL) được đọc thêm một tầng.

| Dòng tiền | Số tiền | UTC | Chữ ký |
|---|---|---|---|
| deployer COGE → 5h7FVZ… (địa chỉ nạp) | 90,0000 SOL | 21/11/2026 20:50:14 | 5pWEHZEBfx2sdgeFtMZJdfhNCVJpjko4eYzpLyypUkfxyiYmywV9e9yvKkscbXFzj7N92cb1tagg9oGjUQu3bhYp |
| 5h7FVZ… → 6tckHF… sau 10 giây (phí do 9WL2A8… trả) | 90,0001 SOL | 21/11/2026 20:50:24 | 2RAKSR2CRZcS5xSuofPneTqdsNJbcPZYNRKvwEDqstuTrZU8Su9Bgtu9cpGEik3FAorvaNgCD2JNwaMjUcwb7RGn |
| 6tckHF… → CDUCN52… (rút) | 27,2364 SOL | 23/11/2026 15:12:55 | 2iaKkRdWs3CZ7WnC3pWX4tLg8H66dd6FnKQfvzYEkNkWQJTqJZndj51wbkHJvQ2c4jKs66wEoPCH7WEV39KDYJHq |
| CDUCN52… → deployer SCINU, 30 phút trước khi tạo coin | 27,2357 SOL | 23/11/2026 15:15:55 | 4ScYXFPDjR3ueMKQZx6QWPrbQVc2CNdSmhV2tqxzDu6F5QzzrtZ75kJxPpD1SiSuPVHoftSM79rDTWQ5Cp5oV7rQ |
| C85yFg… → DMniCJ… (nguồn của nguồn vốn 4Yy3x…) | 150,0000 SOL | 31/10/2026 12:27:24 | 2iLDhHNHKtA4iXBNCWcRfpP2vzwUNZw74Chx7NomzUk7eRyioDUBvc1iGTABtC9sXfoodunAGtaboWhKn45iaxj |
| DMniCJ… → 52N53P… (địa chỉ nạp) | 82,2229 SOL | 03/12/2026 07:06:35 | 59BpTRBQiffYpRVwKYmaxYH7ouvoin1aCfZXUY62K3rMdbHqss3YCoqjeqGZbZHtqMkRUnYGXZ1ACq3kNLnHhAcy |
| 52N53P… → 6tckHF… sau 1 giây (phí do 9WL2A8… trả) | 82,2231 SOL | 03/12/2026 07:06:36 | 4zvNzfdsByuZbhsx8xjeboi1NfxorCpCkf1Cb4WrsmrwhiGAubx25TpBejTARBB3oHjZqt149QZigDogLPgzhonr |
| DMniCJ… → 3gTNcB… (địa chỉ nạp) | 41,1115 SOL | 03/12/2026 07:10:00 | 63mdNxYq51UdbWPiFbNQzLHscnT7YqyTcmnFfMUpttN7qSmZ852Zdya2NYXXxtrknu4r3JgpDv8kdVUTa5vXNER1 |
| 3gTNcB… → 6tckHF… sau 2 giây (phí do 9WL2A8… trả) | 41,1116 SOL | 03/12/2026 07:10:02 | 5MDdCNN2fGszLLLtB6vszxLDQkafVAnfADy8hFX8qNNXnNSWN3yTk7589WKAeAqRKi9DD2ZUM4Jft2ZHfPhtRBPv |
| DjoDYT… → deployer QBTC, 1 giây trước khi tạo QBTC (qua tài khoản WSOL tạm) | 91,0418 SOL | 05/12/2026 03:35:55 | NmtfKAVzcJAsAiT86xnG8AntmMbPuLRadoHYZ4yehHFEqubqrjueCoBbfCCuaKHN6tnarnA7dQz3o5wnSbS8sBH |
| deployer QBTC → DjoDYT…, 2 phút sau khi tạo (qua tài khoản WSOL tạm) | 1.300,0000 SOL | 05/12/2026 03:37:33 | 47RKG6f7Tqqpz5xot7GQU4S9hTAiLVriWHFEuP51RDZHYshbyWQrEFwnzJUW9S2z8MxuhJ3uoDvgrGH7PA3rvcnB |
| deployer SQI → 6XUrVE… | 40,0000 SOL | 06/12/2026 00:57:20 | 2Mu1FoKtYUQGuxKaAQJ9d9tYqcqy7eW6Yq7UbvFHeG2omeUKBd3kmZGa3mTLXguVZkkwkoJR4fAy9niMSpaaqVL |
| 2oVk6u… → 6XUrVE…, 52 phút trước khi tạo SQI | 94,1143 SOL | 03/12/2026 16:44:34 | 2phCxheqvArcyCGwpYaHMe6apnGfcv6nYbrxgefGzaKw28o93rXPvsK1Ng7gnPx3EgsH9gnxopSoYN3J5HFoF5MU |
| 6XUrVE… → Ahg619… | 80,0000 SOL | 03/12/2026 16:49:03 | 2LvN36wuAW6nrH52mXchfZg3FKr9W9PHE2sU4XKBPbYEqzzKPZ5hx7fZpuoLGYfm3Ezo3X96Ur8iDYtdSKaUeYxS |
| Ahg619… → 6XUrVE… sau 4 phút (gửi lại sau khi giao dịch) | 77,8795 SOL | 03/12/2026 16:53:59 | 5spK7Rrj2fMGocm3nqXpq9Hit1aNFfACnJQM3wvSzzRFM5PQPGxo8Annh8dL1SzQ9Gsk8w1rFspe68Svkz2aa4TW |
| GJZvmQ… (nhận 12 SOL từ 6XUrVE…) → 5tzF… = sàn “Binance 2” | 50,9126 SOL | 13/05/2024 21:24:06 | 3Ua5dXYbZw9Y2AkZKga1wovHRM4tkruwUfGzavkYS5RMVP1DmU16rGvuSEpgdyg7JiQKJNgKQXp9e73rMKgUt3Kf |

- 6tck…LoDQ (mục rút gọn ‘nhánh SCINU’) khôi phục duy nhất = 6tckHFBpiJ8YgYN8FUskvtvTpXQZ55g5LHeo1kvELoDQ. Ví này giữ 31.716 SOL và có 1.000 giao dịch trong ~3 giờ (08/12/2026): ví nóng cỡ sàn. 5h7FVZ…, 52N53P…, 3gTNcB… chỉ có 2–3 giao dịch, nhận rồi đẩy sang 6tckHF… trong 1–10 giây, phí do cùng 9WL2A89YBr6X47ABKYNzPentWiBA3H8tpaiuf5CaYHx6 trả: mẫu gom tiền từ địa chỉ nạp của sàn. → 6tckHF… là điểm hội tụ của một SÀN, KHÔNG phải bằng chứng cùng chủ; deployer COGE và DMniCJ… nạp vào các địa chỉ nạp khác nhau, nên cũng không nối được hai bên với nhau qua sàn này.
- DjoDYT… cấp 91,04 SOL cho deployer QBTC 1 giây trước khi tạo coin và nhận lại 1.300 SOL 2 phút sau (cả hai qua tài khoản WSOL tạm): quan hệ trực tiếp hai chiều. DjoDYT… có 1.000 giao dịch trong ~9,5 giờ, số dư 147,88 SOL, chưa có nhãn: chưa phân định được là ví vận hành hay dịch vụ (OTC / sàn).
- 6XUrVE… (nhận 137,72 + 40 SOL từ deployer SQI) là ví điều phối: chuyển 80 / 66 / 37 / 20 / 15 / 12 SOL cho các ví giao dịch, nhiều ví gửi lại gần đủ sau vài phút (Ahg619…, CozXuM…, 8gqW9b…). Nhận 94,11 SOL từ 2oVk6u… 52 phút trước khi tạo SQI. Một ví nhận (GJZvmQ…) từng nạp vào Binance 2.
- DMniCJ… (nguồn vốn bot 4Yy3x…) nhận 150 SOL từ C85yFg…; C85yFg… nhận 40 SOL từ Eh4Vq9…, ví mà DMniCJ… từng chuyển 3 SOL: ba ví có dòng tiền vòng với nhau. Không thấy liên hệ trực tiếp với 4 deployer.

## IX. GIỚI HẠN VÀ VIỆC TIẾP THEO

- Ví bận (4Yy3x…, ZXez… QBTC, CuCApc…) được đọc có mục tiêu: lịch sử tài khoản token của từng coin, 40 giao dịch quanh mỗi mốc, 25 giao dịch đầu đời; không đọc toàn bộ hàng chục nghìn giao dịch. CuCApc… (> 4.000 chữ ký) chỉ xác minh qua giao dịch với CTk.
- QBTC có hơn 150.000 chữ ký: chưa lùi tới giao dịch tạo bằng phân trang mint (giao dịch tạo đã xác minh trực tiếp bằng chữ ký trong tài liệu).
- 7 ví và 3 chữ ký rút gọn chưa khôi phục: không xuất hiện trong giao dịch đã đọc (CDUC…6B1m có 2 ứng viên, giữ nguyên). Cần phần địa chỉ / chữ ký đầy đủ từ nguồn gốc, hoặc mở rộng đọc lịch sử ví liên quan.
- Đã truy 2 tầng (mục VIII). Bước tiếp nếu cần: phân định DjoDYT… (đọc sâu hơn các giao dịch quanh 05/12/2026), truy 2oVk6u… (nguồn 94 SOL của 6XUrVE… trước khi tạo SQI) và C85yFg… / Eh4Vq9… (nguồn của DMniCJ…).
