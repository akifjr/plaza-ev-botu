#!/usr/bin/env python3
"""
Plaza (plaza.newnewnew.space) Yeni Öğrenci Evi İlan Bildirim Botu.
Ekstra kütüphane gerektirmez — sadece Python 3 standart kütüphanesi ile çalışır.

Kullanım:
  python3 bot.py               -> Botu sürekli çalışır modda başlatır
  python3 bot.py --test        -> Mevcut ilanları kontrol eder ve test bildirimi yollar
  python3 bot.py --get-chat-id -> Telegram Chat ID'ni otomatik bulur
"""

from __future__ import annotations

import html
import json
import os
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
SEEN_FILE = BASE_DIR / "seen_ids.json"
SUBSCRIBERS_FILE = BASE_DIR / "subscribers.json"

API_URL = "https://mosaic-plaza-aanbodapi.zig365.nl/api/v1/actueel-aanbod"
DETAIL_BASE_URL = "https://plaza.newnewnew.space/aanbod/huurwoningen/details"
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) PlazaHousingAlertBot/1.0"


def build_ssl_context() -> ssl.SSLContext:
    """macOS python.org kurulumlarında eksik CA sertifikası sorununu otomatik çözer."""
    try:
        import certifi  # type: ignore

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass

    defaults = ssl.get_default_verify_paths()
    if defaults.cafile and os.path.exists(defaults.cafile):
        return ssl.create_default_context()

    for candidate in ("/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem"):
        if os.path.exists(candidate):
            return ssl.create_default_context(cafile=candidate)

    return ssl.create_default_context()


SSL_CONTEXT = build_ssl_context()


def load_env(path: Path) -> dict[str, str]:
    """Basit .env dosya okuyucu (ekstra paket gerektirmez)."""
    config: dict[str, str] = {}
    if not path.exists():
        return config
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        config[key] = value
    return config


def get_config() -> dict[str, Any]:
    file_env = load_env(ENV_FILE)

    def val(key: str, default: str = "") -> str:
        return os.environ.get(key, file_env.get(key, default)).strip()

    cities_raw = val("CITIES", "")
    cities = [c.strip().lower() for c in cities_raw.split(",") if c.strip()]

    max_rent_raw = val("MAX_RENT", "")
    max_rent: float | None = None
    if max_rent_raw:
        try:
            max_rent = float(max_rent_raw.replace(",", "."))
        except ValueError:
            print(f"[UYARI] MAX_RENT geçersiz ('{max_rent_raw}'), fiyat filtresi kapatıldı.")

    try:
        interval = max(30, int(val("CHECK_INTERVAL", "60")))
    except ValueError:
        interval = 60

    chat_ids_raw = val("TELEGRAM_CHAT_ID", "")
    chat_ids = [c.strip() for c in chat_ids_raw.split(",") if c.strip()]

    return {
        "telegram_token": val("TELEGRAM_BOT_TOKEN", ""),
        "telegram_chat_id": chat_ids[0] if chat_ids else "",
        "telegram_chat_ids": chat_ids,
        "auto_subscribe": val("AUTO_SUBSCRIBE", "true").lower() in {"1", "true", "evet", "yes"},
        "country": val("COUNTRY", "Nederland").lower(),
        "cities": cities,
        "max_rent": max_rent,
        "student_only": val("STUDENT_ONLY", "false").lower() in {"1", "true", "evet", "yes"},
        "check_interval": interval,
        "mac_notify": val("MAC_NOTIFY", "true").lower() in {"1", "true", "evet", "yes"},
    }


def http_get_json(url: str, timeout: int = 20) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_post_json(url: str, payload: dict[str, Any], timeout: int = 20) -> Any:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_all_listings() -> list[dict[str, Any]]:
    """Plaza API'sinden tüm aktif ilanları sayfalamalı olarak çeker."""
    listings: list[dict[str, Any]] = []
    page = 0
    limit = 100

    while True:
        url = f"{API_URL}?limit={limit}&page={page}"
        response = http_get_json(url)
        batch = response.get("data") or []
        listings.extend(batch)

        meta = response.get("_metadata") or {}
        page_count = int(meta.get("page_count") or 1)
        page += 1
        if page >= page_count or not batch:
            break

    return listings


def normalize_listing(item: dict[str, Any]) -> dict[str, Any]:
    """API kaydından temiz ve okunaklı ilan bilgisi çıkarır."""
    listing_id = str(item.get("id") or item.get("ID") or "")
    street = (item.get("street") or "").strip()
    house_no = str(item.get("houseNumber") or "").strip()
    addition = (item.get("houseNumberAddition") or "").strip()
    address = " ".join(part for part in [street, house_no, addition] if part).strip()

    city_obj = item.get("city") or {}
    city = (city_obj.get("name") if isinstance(city_obj, dict) else str(city_obj or "")).strip()

    land_obj = item.get("land") or {}
    country = (land_obj.get("name") if isinstance(land_obj, dict) else str(land_obj or "")).strip()

    dwelling_obj = item.get("dwellingType") or {}
    category = (dwelling_obj.get("categorie") or "").strip().lower() if isinstance(dwelling_obj, dict) else ""
    dwelling_type = (
        dwelling_obj.get("localizedName") or dwelling_obj.get("name") or "Konut"
        if isinstance(dwelling_obj, dict)
        else "Konut"
    )

    groups_raw = item.get("doelgroepen") or []
    group_codes: list[str] = []
    group_names: list[str] = []
    for g in groups_raw:
        if isinstance(g, dict):
            if g.get("code"):
                group_codes.append(str(g["code"]).lower())
            if g.get("localizedNaam"):
                group_names.append(str(g["localizedNaam"]))

    total_rent = item.get("totalRent")
    net_rent = item.get("netRent")
    area = item.get("areaDwelling")

    available_raw = item.get("availableFromDate") or ""
    available_date = available_raw[:10] if isinstance(available_raw, str) and len(available_raw) >= 10 else "Belirtilmemiş"

    pub_raw = item.get("publicationDate") or ""
    pub_date = pub_raw[:16].replace("T", " ") if isinstance(pub_raw, str) and len(pub_raw) >= 16 else ""

    url_key = (item.get("urlKey") or "").strip()
    url = f"{DETAIL_BASE_URL}/{url_key}" if url_key else "https://plaza.newnewnew.space/aanbod/wonen"

    return {
        "id": listing_id,
        "address": address or f"İlan #{listing_id}",
        "city": city or "Bilinmiyor",
        "country": country,
        "category": category,
        "dwelling_type": dwelling_type,
        "group_codes": group_codes,
        "groups": ", ".join(group_names) if group_names else "Genel",
        "total_rent": float(total_rent) if total_rent is not None else None,
        "net_rent": float(net_rent) if net_rent is not None else None,
        "area": area,
        "available_date": available_date,
        "publication_date": pub_date,
        "url": url,
    }


def matches_filters(listing: dict[str, Any], cfg: dict[str, Any]) -> bool:
    # Sadece konut ilanlarını al (otopark / depo / ofis gibi ilanları ele)
    if listing["category"] != "woning":
        return False

    # Ülke filtresi (varsayılan: Nederland)
    if cfg["country"] and listing["country"].lower() != cfg["country"]:
        return False

    # Şehir filtresi (boşsa tüm şehirler)
    if cfg["cities"]:
        city_lower = listing["city"].lower()
        if not any(c in city_lower for c in cfg["cities"]):
            return False

    # Maksimum kira filtresi (toplam kira üzerinden)
    if cfg["max_rent"] is not None:
        rent = listing["total_rent"] if listing["total_rent"] is not None else listing["net_rent"]
        if rent is not None and rent > cfg["max_rent"]:
            return False

    # Sadece öğrenci ilanları filtresi
    if cfg["student_only"] and "student" not in listing["group_codes"]:
        return False

    return True


def format_price(value: float | None) -> str:
    if value is None:
        return "Belirtilmemiş"
    if value == int(value):
        return f"€{int(value)}"
    return f"€{value:.2f}"


def format_telegram_message(listing: dict[str, Any], prefix: str = "🚨 YENİ PLAZA İLANI!") -> str:
    rent_str = format_price(listing["total_rent"])
    if listing["net_rent"] is not None and listing["net_rent"] != listing["total_rent"]:
        rent_str += f" (Net: {format_price(listing['net_rent'])})"

    area_str = f"{listing['area']} m²" if listing["area"] else "Belirtilmemiş"

    return (
        f"<b>{html.escape(prefix)}</b>\n\n"
        f"🏠 <b>{html.escape(listing['address'])}</b>\n"
        f"📍 Şehir: <b>{html.escape(listing['city'])}</b>\n"
        f"💶 Kira: <b>{html.escape(rent_str)}</b>\n"
        f"📐 Tip / Alan: {html.escape(listing['dwelling_type'])} • {html.escape(area_str)}\n"
        f"👥 Hedef Grup: {html.escape(listing['groups'])}\n"
        f"📅 Müsaitlik: {html.escape(listing['available_date'])}\n\n"
        f"🔗 <a href=\"{html.escape(listing['url'])}\">İlana Hemen Git ve Başvur</a>"
    )


def send_telegram(token: str, chat_id: str, text: str) -> bool:
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    try:
        res = http_post_json(url, payload)
        return bool(res.get("ok"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        print(f"[HATA] Telegram gönderilemedi (HTTP {e.code}): {body}")
        return False
    except Exception as e:
        print(f"[HATA] Telegram bağlantı hatası: {e}")
        return False


def send_mac_notification(title: str, message: str) -> None:
    """macOS masaüstü bildirimi gönderir."""
    if sys.platform != "darwin":
        return
    safe_title = title.replace('"', '\\"')
    safe_msg = message.replace('"', '\\"')
    script = f'display notification "{safe_msg}" with title "{safe_title}" sound name "Glass"'
    try:
        subprocess.run(["osascript", "-e", script], check=False, capture_output=True)
    except Exception:
        pass


def load_seen_ids() -> set[str]:
    if not SEEN_FILE.exists():
        return set()
    try:
        data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
        return set(str(x) for x in data)
    except Exception:
        return set()


def save_seen_ids(seen_ids: set[str]) -> None:
    SEEN_FILE.write_text(json.dumps(sorted(seen_ids), indent=2), encoding="utf-8")


def load_subscribers() -> dict[str, Any]:
    if not SUBSCRIBERS_FILE.exists():
        return {"offset": 0, "chat_ids": []}
    try:
        data = json.loads(SUBSCRIBERS_FILE.read_text(encoding="utf-8"))
        return {
            "offset": int(data.get("offset") or 0),
            "chat_ids": [str(x) for x in (data.get("chat_ids") or [])],
        }
    except Exception:
        return {"offset": 0, "chat_ids": []}


def save_subscribers(state: dict[str, Any]) -> None:
    clean = {
        "offset": int(state.get("offset") or 0),
        "chat_ids": sorted(set(str(x) for x in (state.get("chat_ids") or []))),
    }
    SUBSCRIBERS_FILE.write_text(json.dumps(clean, indent=2), encoding="utf-8")


def sync_subscribers(cfg: dict[str, Any]) -> list[str]:
    """Bota /start yazan yeni kullanıcıları otomatik abone yapar, /stop yazanları çıkarır."""
    token = cfg["telegram_token"]
    state = load_subscribers()
    subs = set(state["chat_ids"])
    offset = int(state["offset"])
    changed = False

    if cfg["auto_subscribe"] and token:
        try:
            url = f"https://api.telegram.org/bot{token}/getUpdates?timeout=0"
            if offset > 0:
                url += f"&offset={offset}"
            data = http_get_json(url)
            results = data.get("result") or []

            city_label = ", ".join(c.title() for c in cfg["cities"]) if cfg["cities"] else "Tüm Hollanda"
            rent_label = f"maks {format_price(cfg['max_rent'])}" if cfg["max_rent"] is not None else "sınırsız bütçe"

            for upd in results:
                upd_id = upd.get("update_id")
                if upd_id is not None and int(upd_id) >= offset:
                    offset = int(upd_id) + 1
                    changed = True

                msg = upd.get("message") or {}
                chat = msg.get("chat") or {}
                cid_val = chat.get("id")
                if cid_val is None:
                    continue
                cid = str(cid_val)
                text = (msg.get("text") or "").strip().lower()

                if text.startswith("/stop") or text in {"durdur", "iptal", "çık", "cik"}:
                    if cid in subs:
                        subs.remove(cid)
                        changed = True
                    send_telegram(
                        token,
                        cid,
                        "🔕 Plaza ilan bildirimlerin durduruldu.\nTekrar açmak istersen /start yazabilirsin.",
                    )
                else:
                    if cid not in subs:
                        subs.add(cid)
                        changed = True
                        send_telegram(
                            token,
                            cid,
                            f"✅ <b>Abone oldun!</b>\n"
                            f"Plaza'da <b>{html.escape(city_label)}</b> ({html.escape(rent_label)}) için yeni ilan çıktığında sana da anında bildirim göndereceğim.\n\n"
                            f"Bildirimleri durdurmak için /stop yazabilirsin.",
                        )
                    elif text.startswith("/start"):
                        send_telegram(
                            token,
                            cid,
                            f"👋 Zaten abonesin! <b>{html.escape(city_label)}</b> ({html.escape(rent_label)}) için yeni ilanlar çıktığında haber vereceğim.",
                        )
        except Exception as e:
            print(f"[UYARI] Abone kontrolü sırasında hata: {e}")

    if changed:
        save_subscribers({"offset": offset, "chat_ids": sorted(subs)})

    # .env veya Secrets içindeki sabit Chat ID'leri her zaman dahil et
    all_targets = sorted(subs | set(cfg["telegram_chat_ids"]))
    return all_targets


def broadcast_telegram(token: str, chat_ids: list[str], text: str) -> int:
    """Mesajı abone olan tüm Telegram kullanıcılarına gönderir."""
    if not token or not chat_ids:
        return 0
    sent = 0
    for cid in chat_ids:
        if send_telegram(token, cid, text):
            sent += 1
    return sent


def update_env_value(key: str, value: str) -> None:
    """Belirtilen anahtarı .env dosyasında günceller veya ekler."""
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    updated = False
    new_lines: list[str] = []
    for line in lines:
        if line.strip().startswith(f"{key}="):
            new_lines.append(f"{key}={value}")
            updated = True
        else:
            new_lines.append(line)
    if not updated:
        new_lines.append(f"{key}={value}")
    ENV_FILE.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def run_setup() -> int:
    """Dosya düzenlemeye gerek kalmadan Telegram kurulumunu adım adım yapar."""
    print("=" * 55)
    print("🛠️  Plaza Ev Botu — Hızlı Telegram Kurulumu")
    print("=" * 55)
    print("1) Telegram'da @BotFather'a /newbot yazıp aldığın token'ı yapıştır.")
    token = input("TELEGRAM_BOT_TOKEN: ").strip().strip('"').strip("'")
    if not token:
        print("Token boş bırakılamaz.")
        return 1

    print("\nToken doğrulanıyor...")
    try:
        me = http_get_json(f"https://api.telegram.org/bot{token}/getMe")
        if not me.get("ok"):
            print("Geçersiz token! @BotFather'dan aldığın kodu kontrol et.")
            return 1
        bot_username = (me.get("result") or {}).get("username") or ""
    except Exception as e:
        print(f"Token doğrulanamadı: {e}")
        return 1

    update_env_value("TELEGRAM_BOT_TOKEN", token)
    print(f"Harika! Bot bulundu: @{bot_username} (Token .env dosyasına kaydedildi ✅)\n")

    if bot_username:
        print(f"2) Şimdi Telegram'da https://t.me/{bot_username} sohbetini aç ve 'Başlat' (/start) tuşuna bas.")
    else:
        print("2) Şimdi Telegram'da yeni oluşturduğun botun sohbetini aç ve '/start' yaz.")

    chat_id = ""
    while not chat_id:
        input("Telegram'da /start yazdıktan sonra burada Enter'a bas...")
        try:
            data = http_get_json(f"https://api.telegram.org/bot{token}/getUpdates")
            for upd in reversed(data.get("result") or []):
                msg = upd.get("message") or upd.get("channel_post") or {}
                cid = (msg.get("chat") or {}).get("id")
                if cid is not None:
                    chat_id = str(cid)
                    break
        except Exception as e:
            print(f"Telegram kontrol edilirken hata oluştu: {e}")
            return 1

        if not chat_id:
            print("Henüz mesaj görünmüyor — Telegram'da botuna /start veya 'merhaba' yazıp tekrar Enter'a bas.\n")

    update_env_value("TELEGRAM_CHAT_ID", chat_id)
    print(f"Chat ID bulundu ve kaydedildi: {chat_id} ✅\n")

    print("3) Bağlantı test ediliyor (telefonuna test mesajı gönderilecek)...")
    run_test(get_config())
    print("\nKurulum tamamlandı! Botu başlatmak için şunu çalıştır:")
    print("  python3 bot.py")
    return 0


def detect_chat_id(cfg: dict[str, Any]) -> int:
    token = cfg["telegram_token"]
    if not token:
        print("Önce .env dosyasına TELEGRAM_BOT_TOKEN değerini yazmalısın.")
        return 1

    url = f"https://api.telegram.org/bot{token}/getUpdates"
    try:
        data = http_get_json(url)
    except Exception as e:
        print(f"Telegram API'sine ulaşılamadı: {e}")
        return 1

    results = data.get("result") or []
    chats: dict[str, str] = {}
    for upd in results:
        msg = upd.get("message") or upd.get("channel_post") or {}
        chat = msg.get("chat") or {}
        cid = chat.get("id")
        if cid is not None:
            name = chat.get("username") or chat.get("first_name") or chat.get("title") or "Bilinmiyor"
            chats[str(cid)] = str(name)

    if not chats:
        print("Henüz mesaj bulunamadı!")
        print("Telegram'da oluşturduğun bota gidip '/start' veya 'merhaba' yaz, sonra bu komutu tekrar çalıştır.")
        return 1

    print("Bulunan Telegram Chat ID'leri:")
    for cid, name in chats.items():
        print(f"  CHAT_ID: {cid}  (Kullanıcı: {name})")
    print("\nBu numarayı .env dosyasındaki TELEGRAM_CHAT_ID= satırına yapıştırabilirsin.")
    return 0


def run_test(cfg: dict[str, Any]) -> int:
    print("Plaza'daki güncel ilanlar kontrol ediliyor...\n")
    raw_items = fetch_all_listings()
    normalized = [normalize_listing(item) for item in raw_items]
    matched = [x for x in normalized if matches_filters(x, cfg)]

    print(f"Toplam aktif kayıt (otopark vb. dahil): {len(raw_items)}")
    print(f"Filtrelerine uyan konut ilanı sayısı : {len(matched)}\n")

    for i, item in enumerate(matched[:10], 1):
        rent = format_price(item["total_rent"])
        area = f"{item['area']} m²" if item["area"] else "-"
        print(f"{i}. [{item['city']}] {item['address']} | {rent} | {area} | {item['groups']}")
        print(f"   {item['url']}")

    if cfg["telegram_token"] and cfg["telegram_chat_id"]:
        if matched:
            msg = format_telegram_message(matched[0], prefix="✅ TEST MESAJI (Bot Çalışıyor!)")
        else:
            msg = "✅ <b>Plaza Botu Test Mesajı</b>\nBot başarıyla bağlandı! Şu an filtrelerine uyan aktif ilan yok, yeni ilan çıktığında hemen haber vereceğim."
        ok = send_telegram(cfg["telegram_token"], cfg["telegram_chat_id"], msg)
        print("\nTelegram test mesajı:", "GÖNDERİLDİ ✅" if ok else "GÖNDERİLEMEDİ ❌")
    else:
        print("\nNot: .env dosyasında TELEGRAM_BOT_TOKEN ve TELEGRAM_CHAT_ID henüz ayarlanmamış.")

    return 0


def run_monitor(cfg: dict[str, Any]) -> int:
    has_token = bool(cfg["telegram_token"])
    print("=" * 55)
    print("🏠 Plaza (plaza.newnewnew.space) İlan Takip Botu Başladı")
    print("=" * 55)
    print(f"Ülke filtresi   : {cfg['country'] or 'Tümü'}")
    print(f"Şehir filtresi  : {', '.join(cfg['cities']) if cfg['cities'] else 'Tüm şehirler'}")
    print(f"Maksimum kira   : {format_price(cfg['max_rent']) if cfg['max_rent'] else 'Sınırsız'}")
    print(f"Sadece öğrenci  : {'Evet' if cfg['student_only'] else 'Hayır'}")
    print(f"Kontrol sıklığı : Her {cfg['check_interval']} saniyede bir")
    print(f"Otomatik abone  : {'Açık (/start ile herkes abone olabilir) ✅' if cfg['auto_subscribe'] else 'Kapalı'}")
    print(f"Telegram        : {'Aktif ✅' if has_token else 'Ayarlanmamış (sadece terminal/Mac bildirimi)'}")
    print("Durdurmak için  : Ctrl + C\n")

    seen_ids = load_seen_ids()
    first_run = len(seen_ids) == 0

    while True:
        now = datetime.now().strftime("%H:%M:%S")
        try:
            target_chat_ids = sync_subscribers(cfg) if has_token else []
            raw_items = fetch_all_listings()
            normalized = [normalize_listing(item) for item in raw_items]
            matched = [x for x in normalized if matches_filters(x, cfg)]

            if first_run:
                seen_ids.update(item["id"] for item in normalized if item["id"])
                save_seen_ids(seen_ids)
                first_run = False
                print(
                    f"[{now}] İlk tarama tamamlandı. {len(matched)} uygun ilan kaydedildi "
                    f"(Aktif abone: {len(target_chat_ids)}); artık YENİ ilanlar bekleniyor..."
                )
                if has_token and target_chat_ids:
                    intro = (
                        f"🤖 <b>Plaza İlan Botu Başlatıldı!</b>\n"
                        f"Şu an filtrelerine uyan <b>{len(matched)}</b> mevcut ilan var.\n"
                        f"Bundan sonra eklenen her yeni ilanı saniyeler içinde buraya göndereceğim."
                    )
                    broadcast_telegram(cfg["telegram_token"], target_chat_ids, intro)
            else:
                new_matched = [item for item in matched if item["id"] and item["id"] not in seen_ids]
                seen_ids.update(item["id"] for item in normalized if item["id"])
                save_seen_ids(seen_ids)

                if new_matched:
                    print(f"[{now}] 🚨 {len(new_matched)} YENİ İLAN BULUNDU! ({len(target_chat_ids)} aboneye gönderiliyor)")
                    for item in new_matched:
                        rent = format_price(item["total_rent"])
                        print(f"  -> [{item['city']}] {item['address']} ({rent}) -> {item['url']}")
                        if has_token and target_chat_ids:
                            broadcast_telegram(
                                cfg["telegram_token"],
                                target_chat_ids,
                                format_telegram_message(item),
                            )
                        if cfg["mac_notify"]:
                            send_mac_notification(
                                f"Yeni Plaza İlanı: {item['city']}",
                                f"{item['address']} - {rent}",
                            )
                else:
                    print(f"[{now}] Yeni ilan yok. (Aktif uygun ilan: {len(matched)} | Abone: {len(target_chat_ids)})")

        except KeyboardInterrupt:
            print("\nBot durduruldu. Görüşürüz!")
            return 0
        except Exception as e:
            print(f"[{now}] [UYARI] Kontrol sırasında hata oluştu (tekrar denenecek): {e}")

        try:
            time.sleep(cfg["check_interval"])
        except KeyboardInterrupt:
            print("\nBot durduruldu. Görüşürüz!")
            return 0


def run_once(cfg: dict[str, Any]) -> int:
    """Tek seferlik kontrol yapar (GitHub Actions / bulut zamanlayıcı için)."""
    has_token = bool(cfg["telegram_token"])
    target_chat_ids = sync_subscribers(cfg) if has_token else []

    seen_ids = load_seen_ids()
    first_run = len(seen_ids) == 0

    raw_items = fetch_all_listings()
    normalized = [normalize_listing(item) for item in raw_items]
    matched = [x for x in normalized if matches_filters(x, cfg)]
    current_ids = {item["id"] for item in normalized if item["id"]}

    if first_run:
        save_seen_ids(current_ids)
        print(f"İlk bulut taraması tamamlandı. {len(matched)} uygun ilan kaydedildi. (Abone: {len(target_chat_ids)})")
        if has_token and target_chat_ids:
            intro = (
                f"☁️ <b>Plaza 7/24 Bulut Takibi Başladı!</b>\n"
                f"Filtre: {', '.join(cfg['cities']) or 'Tümü'} • Maks {format_price(cfg['max_rent']) if cfg['max_rent'] else 'Sınırsız'}\n"
                f"Şu an uygun <b>{len(matched)}</b> mevcut ilan var. Bundan sonra eklenen her yeni ilanı hemen buraya göndereceğim."
            )
            broadcast_telegram(cfg["telegram_token"], target_chat_ids, intro)
            for item in matched[:3]:
                broadcast_telegram(
                    cfg["telegram_token"],
                    target_chat_ids,
                    format_telegram_message(item, prefix="📌 Şu An Aktif İlan"),
                )
        return 0

    new_matched = [item for item in matched if item["id"] and item["id"] not in seen_ids]
    new_all_ids = current_ids - seen_ids
    if new_all_ids:
        seen_ids.update(new_all_ids)
        save_seen_ids(seen_ids)

    if new_matched:
        print(f"🚨 {len(new_matched)} YENİ İLAN BULUNDU! ({len(target_chat_ids)} aboneye gönderiliyor)")
        for item in new_matched:
            rent = format_price(item["total_rent"])
            print(f"  -> [{item['city']}] {item['address']} ({rent}) -> {item['url']}")
            if has_token and target_chat_ids:
                broadcast_telegram(
                    cfg["telegram_token"],
                    target_chat_ids,
                    format_telegram_message(item),
                )
    else:
        print(f"Yeni ilan yok. (Aktif uygun ilan: {len(matched)} | Abone: {len(target_chat_ids)})")

    return 0


def run_loop(cfg: dict[str, Any], minutes: float = 5.0) -> int:
    """Belirtilen dakika boyunca her 60 sn'de Plaza'yı, her 10 sn'de Telegram'ı kontrol eder."""
    has_token = bool(cfg["telegram_token"])
    duration_sec = max(30.0, minutes * 60.0)
    plaza_interval = float(cfg["check_interval"])
    end_time = time.monotonic() + duration_sec
    next_plaza_check = 0.0

    print(
        f"⚡ Hızlı bulut döngüsü başladı ({minutes:g} dk | "
        f"Plaza: {int(plaza_interval)} sn, Telegram /start: 10 sn)"
    )

    while True:
        now_mono = time.monotonic()

        if now_mono >= next_plaza_check:
            try:
                run_once(cfg)
            except Exception as e:
                print(f"[UYARI] Plaza kontrol hatası (tekrar denenecek): {e}")
            next_plaza_check = time.monotonic() + plaza_interval
        elif has_token:
            try:
                sync_subscribers(cfg)
            except Exception as e:
                print(f"[UYARI] Telegram abone kontrol hatası: {e}")

        remaining = end_time - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(10.0, remaining))

    print("Hızlı bulut döngüsü tamamlandı.")
    return 0


def main() -> int:
    cfg = get_config()
    raw_args = sys.argv[1:]
    args = set(raw_args)

    if "--setup" in args:
        return run_setup()
    if "--get-chat-id" in args:
        return detect_chat_id(cfg)
    if "--test" in args:
        return run_test(cfg)
    if "--once" in args:
        return run_once(cfg)
    if "--loop" in args:
        minutes = 5.0
        idx = raw_args.index("--loop")
        if idx + 1 < len(raw_args):
            try:
                minutes = float(raw_args[idx + 1])
            except ValueError:
                pass
        return run_loop(cfg, minutes=minutes)
    return run_monitor(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
