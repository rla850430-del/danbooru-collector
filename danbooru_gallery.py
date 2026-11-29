from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, urlencode, unquote
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from pathlib import Path
from threading import Thread, Event, Lock
import json, re, time, sys, webbrowser, base64, subprocess, os
import socket
from datetime import date as Date, datetime, timedelta, timezone

ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
RESOURCE = Path(getattr(sys, "_MEIPASS", ROOT))
API = "https://danbooru.donmai.us"
DATA = ROOT / "watcher_data.json"
PRESETS = ROOT / "watcher_presets.json"
DEST = ROOT / "danbooru_downloads"
HTML = RESOURCE / "danbooru_gallery.html"
guard = Lock()
stop_event = Event()
watch_thread = None
state = {"running": False, "message": "감시를 시작하면 현재 게시물의 최신 위치를 기록하고, 이후 새 게시물부터 저장합니다.", "saved": 0, "last_post": None, "cursor": None, "updated": None, "tags": "", "interval": 60, "user_id": "", "folder_name": "태그 조합", "save_root": str(DEST), "unavailable": 0, "watch_cursors": {}, "backfills": {}, "collection_folders": []}

def current_dest():
    return Path(state.get("save_root") or DEST) / state.get("folder_name", "태그 조합")

def current_file_count():
    folder = current_dest()
    return sum(1 for p in folder.iterdir() if p.is_file()) if folder.exists() else 0

def safe_folder_name(value):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value)).strip(" .")
    return name[:80] or "태그 조합"

def load_data():
    try:
        obj = json.loads(DATA.read_text(encoding="utf-8"))
        state["cursor"] = obj.get("cursor")
        state["saved"] = obj.get("saved", 0)
        state["save_root"] = obj.get("save_root") or str(DEST)
        state["backfill_page"] = obj.get("backfill_page")
        state["backfill_done"] = obj.get("backfill_done", False)
        state["backfill_scanned"] = obj.get("backfill_scanned", 0)
        state["backfill_key"] = obj.get("backfill_key")
        state["watch_cursors"] = obj.get("watch_cursors", {})
        state["backfills"] = obj.get("backfills", {})
    except (OSError, ValueError):
        pass

def persist():
    DATA.write_text(json.dumps({"cursor":state["cursor"],"saved":state["saved"],"save_root":state["save_root"],"backfill_page":state.get("backfill_page"),"backfill_done":state.get("backfill_done",False),"backfill_scanned":state.get("backfill_scanned",0),"backfill_key":state.get("backfill_key"),"watch_cursors":state.get("watch_cursors",{}),"backfills":state.get("backfills",{})}, ensure_ascii=False), encoding="utf-8")

def choose_folder_dialog(initial=""):
    import ctypes as c
    from uuid import UUID

    def guid(value):
        return (c.c_byte * 16).from_buffer_copy(UUID(value).bytes_le)

    def method(obj, slot, *types):
        table = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p))).contents
        return c.WINFUNCTYPE(c.HRESULT, c.c_void_p, *types)(table[slot])

    ole = c.WinDLL("ole32")
    ole.CoInitializeEx.restype = c.HRESULT
    ole.CoCreateInstance.restype = c.HRESULT
    ole.CoInitializeEx(None, 2)
    dialog, item, initial_item, path = (c.c_void_p() for _ in range(4))
    try:
        ole.CoCreateInstance(c.byref(guid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7")), None, 1,
                             c.byref(guid("D57C7288-D4AD-4768-BE02-9D969532D960")), c.byref(dialog))
        method(dialog, 9, c.c_uint)(dialog, 0x20 | 0x40 | 0x800)
        method(dialog, 17, c.c_wchar_p)(dialog, "저장할 상위 폴더를 선택하세요")
        if initial and Path(initial).is_dir():
            shell = c.WinDLL("shell32")
            shell.SHCreateItemFromParsingName.restype = c.HRESULT
            shell.SHCreateItemFromParsingName(c.c_wchar_p(initial), None,
                c.byref(guid("43826D1E-E718-42EE-BC55-A1E261C37BFE")), c.byref(initial_item))
            method(dialog, 12, c.c_void_p)(dialog, initial_item)
        try:
            method(dialog, 3, c.c_void_p)(dialog, None)
        except OSError as error:
            if getattr(error, "winerror", 0) & 0xffffffff == 0x800704c7:
                return ""
            raise
        method(dialog, 20, c.POINTER(c.c_void_p))(dialog, c.byref(item))
        method(item, 5, c.c_uint, c.POINTER(c.c_void_p))(item, 0x80058000, c.byref(path))
        return c.wstring_at(path)
    finally:
        if path:
            ole.CoTaskMemFree(path)
        for obj in (item, initial_item, dialog):
            if obj:
                method(obj, 2)(obj)
        ole.CoUninitialize()

def api_posts(tags, limit=100, page=None):
    params={"tags":tags,"limit":limit}
    if page is not None: params["page"]=page
    url = API + "/posts.json?" + urlencode(params)
    req = Request(url, headers={"User-Agent":user_agent(),"Accept":"application/json"})
    with urlopen(req, timeout=35) as r:
        return json.loads(r.read())

def fetch_image(post, folder=None):
    src = post.get("file_url") or post.get("large_file_url")
    if not src: raise RuntimeError("원본 이미지 주소가 응답에 없습니다.")
    req = Request(src, headers={"User-Agent":user_agent()})
    with urlopen(req, timeout=60) as r: blob = r.read()
    ext = re.sub(r"[^a-zA-Z0-9]", "", str(post.get("file_ext") or "jpg"))[:8] or "jpg"
    folder = folder or current_dest()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"danbooru_{post['id']}.{ext}"
    path.write_bytes(blob)
    return path

def user_agent():
    uid = state.get("user_id", "")
    return f"PersonalDanbooruWatcher/1.0 (user #{uid})"

def post_matches(post, positives, negatives, rating):
    post_tags = set((post.get("tag_string") or "").split())
    post_rating = str(post.get("rating") or "")
    def matches_one(tag):
        if tag.startswith("rating:"):
            return post_rating == tag.split(":", 1)[1].lower()
        return tag in post_tags
    return (all(matches_one(t) for t in positives)
            and not any(matches_one(t) for t in negatives)
            and (rating == "all" or post_rating == rating))

def post_in_seoul_date_range(post, date_from, date_to):
    stamp=post.get("created_at")
    if not stamp: return True
    try:
        created=datetime.fromisoformat(str(stamp).replace("Z","+00:00"))
        if created.tzinfo is None: created=created.replace(tzinfo=timezone.utc)
        local_day=created.astimezone(timezone(timedelta(hours=9))).date()
    except (ValueError,TypeError):
        return True
    return (not date_from or local_day>=Date.fromisoformat(date_from)) and (not date_to or local_day<=Date.fromisoformat(date_to))

def watch(positives, negatives, rating, interval):
    try:
        if state["cursor"] is None:
            baseline = api_posts("order:id_desc", 1)
            state["cursor"] = max((int(p["id"]) for p in baseline), default=0)
            persist()
            state["message"] = f"감시 시작. 현재 최신 게시물 #{state['cursor']} 이후부터 저장합니다."
        while not stop_event.is_set():
            # Use one ordinary anchor tag to stay under Danbooru's anonymous tag-search cap.
            # Remaining positive/negative tags are checked against each post locally.
            anchor = next((t for t in positives if not t.startswith("rating:")), None)
            query_parts = [anchor] if anchor else []
            if rating != "all": query_parts.append(f"rating:{rating}")
            query_parts.extend([f"id:>{state['cursor']}", "order:id_asc"])
            query = " ".join(query_parts)
            posts = api_posts(query, 100)
            posts.sort(key=lambda p: int(p.get("id", 0)))
            fresh = [p for p in posts if int(p.get("id",0)) > int(state["cursor"] or 0)]
            for post in fresh:
                if stop_event.is_set(): break
                pid = int(post["id"])
                if post_matches(post, positives, negatives, rating):
                    folder = current_dest()
                    filename = next(folder.glob(f"danbooru_{pid}.*"), None) if folder.exists() else None
                    if not filename:
                        if not (post.get("file_url") or post.get("large_file_url")):
                            state["unavailable"] += 1
                        else:
                            path = fetch_image(post)
                            state["saved"] += 1
                            state["last_post"] = {"id":pid,"url":f"https://danbooru.donmai.us/posts/{pid}","file":path.name,"path":str(path)}
                            state["message"] = f"새 이미지 저장 완료: {path}"
                state["cursor"] = pid
                persist()
            last_path = (state.get("last_post") or {}).get("path")
            last_saved = f" · 마지막 저장: {last_path}" if last_path else ""
            missing=f" · 파일 주소 없음 {state['unavailable']}건 건너뜀" if state["unavailable"] else ""
            state["message"] = f"감시 중 · 현재 폴더 파일 {current_file_count()}장{missing}{last_saved} · 마지막 확인 {time.strftime('%H:%M:%S')}"
            state["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
            stop_event.wait(interval)
    except HTTPError as e:
        state["message"] = f"Danbooru 응답 오류 {e.code}: {e.reason}. 태그 개수 또는 검색 제한을 확인해 주세요."
    except (URLError, TimeoutError) as e:
        # Keep the underlying socket/DNS/TLS reason visible so the UI can distinguish
        # a local network problem from an upstream API error.
        reason = getattr(e, "reason", e)
        state["message"] = f"Danbooru 연결 실패: {reason}. 네트워크 또는 DNS를 확인한 뒤 다시 시작해 주세요."
    except Exception as e:
        state["message"] = f"감시 중 오류: {e}"
    finally:
        state["running"] = False

def backfill(positives, negatives, rating, date_from="", date_to=""):
    limit=100
    try:
        anchor=next((t for t in positives if not t.startswith("rating:")),None)
        parts=[anchor] if anchor else []
        if rating!="all": parts.append(f"rating:{rating}")
        # Danbooru's date metatag follows the request user's timezone. API calls here
        # are anonymous, so widen the server-side range and enforce Korea dates locally.
        query_from=(Date.fromisoformat(date_from)-timedelta(days=1)).isoformat() if date_from else ""
        query_to=(Date.fromisoformat(date_to)+timedelta(days=1)).isoformat() if date_to else ""
        if query_from or query_to: parts.append(f"date:{query_from}..{query_to}")
        parts.append("order:id_desc")
        query=" ".join(parts)
        state["message"]="과거 게시물 가져오기를 준비하는 중…"
        while not stop_event.is_set():
            page=state.get("backfill_page") or 1
            posts=api_posts(query,limit,page)
            posts.sort(key=lambda p:int(p.get("id",0)),reverse=True)
            if not posts:
                state["backfill_done"]=True; state["backfill_page"]=None; persist()
                state["message"]=f"과거 게시물 가져오기 완료 · 스캔 {state['backfill_scanned']}장 · 저장 {current_file_count()}장 · 원본 주소 없는 게시물 {state['unavailable']}건 건너뜀"
                break
            scanned_before=state["backfill_scanned"]
            for post in posts:
                if stop_event.is_set(): break
                pid=int(post["id"])
                if post_in_seoul_date_range(post,date_from,date_to) and post_matches(post,positives,negatives,rating):
                    folder=current_dest()
                    existing=next(folder.glob(f"danbooru_{pid}.*"),None) if folder.exists() else None
                    if not existing:
                        if not (post.get("file_url") or post.get("large_file_url")):
                            state["unavailable"]+=1
                        else:
                            path=fetch_image(post)
                            state["saved"]+=1
                            state["last_post"]={"id":pid,"url":f"https://danbooru.donmai.us/posts/{pid}","file":path.name,"path":str(path)}
                state["backfill_scanned"]+=1
            if stop_event.is_set():
                state["backfill_scanned"]=scanned_before
                persist()
                state["message"]=f"과거 게시물 가져오기 중지됨 · 스캔 {state['backfill_scanned']}장 · 다시 시작하면 이어서 진행합니다."
                break
            oldest=min(int(p["id"]) for p in posts)
            state["backfill_page"]=f"b{oldest}"
            persist()
            state["message"]=f"과거 게시물 가져오는 중 · 스캔 {state['backfill_scanned']}장 · 저장 {current_file_count()}장 · 다음 페이지 #{oldest} 이전"
            if len(posts)<limit:
                state["backfill_done"]=True; state["backfill_page"]=None; persist()
                state["message"]=f"과거 게시물 가져오기 완료 · 스캔 {state['backfill_scanned']}장 · 저장 {current_file_count()}장 · 원본 주소 없는 게시물 {state['unavailable']}건 건너뜀"
                break
            if stop_event.wait(1):
                state["message"]=f"과거 게시물 가져오기 중지됨 · 스캔 {state['backfill_scanned']}장 · 다시 시작하면 이어서 진행합니다."
                break
    except HTTPError as e:
        state["message"]=f"과거 게시물 API 응답 오류 {e.code}: {e.reason}. 잠시 후 다시 시작하면 이어서 진행합니다."
    except (URLError,TimeoutError) as e:
        reason=getattr(e,"reason",e)
        state["message"]=f"Danbooru 연결 실패: {reason}. 네트워크를 확인한 뒤 다시 시작하면 이어서 진행합니다."
    except Exception as e:
        state["message"]=f"과거 게시물 가져오기 오류: {e}. 다시 시작하면 이어서 진행합니다."
    finally:
        state["running"]=False

def profile_progress_key(profile, rating, date_from="", date_to=""):
    return json.dumps({"name":profile["name"],"positive":profile["positive_tags"],"negative":profile["negative_tags"],"rating":rating,"date_from":date_from,"date_to":date_to},sort_keys=True,ensure_ascii=False)

def collection_file_count():
    folders=[Path(p) for p in state.get("collection_folders",[]) if p]
    return sum(1 for folder in folders if folder.exists() for p in folder.iterdir() if p.is_file())

def watch_many(profiles, rating, interval):
    try:
        cursors=state.setdefault("watch_cursors",{})
        state["message"]="선택한 프리셋 감시를 준비하는 중…"
        for profile in profiles:
            if stop_event.is_set(): break
            key=profile_progress_key(profile,rating)
            if key not in cursors:
                baseline=api_posts("order:id_desc",1)
                cursors[key]=max((int(p["id"]) for p in baseline),default=0)
                persist()
                stop_event.wait(1)
        while not stop_event.is_set():
            for profile in profiles:
                if stop_event.is_set(): break
                positives=profile["positive_tags"]; negatives=profile["negative_tags"]
                key=profile_progress_key(profile,rating); cursor=int(cursors.get(key,0))
                anchor=next((t for t in positives if not t.startswith("rating:")),None)
                parts=[anchor] if anchor else []
                if rating!="all": parts.append(f"rating:{rating}")
                parts.extend([f"id:>{cursor}","order:id_asc"])
                posts=api_posts(" ".join(parts),100)
                posts.sort(key=lambda p:int(p.get("id",0)))
                for post in posts:
                    if stop_event.is_set(): break
                    pid=int(post["id"])
                    if pid<=cursor: continue
                    if post_matches(post,positives,negatives,rating):
                        folder=Path(profile["folder"])
                        existing=next(folder.glob(f"danbooru_{pid}.*"),None) if folder.exists() else None
                        if not existing:
                            if not (post.get("file_url") or post.get("large_file_url")):
                                state["unavailable"]+=1
                            else:
                                path=fetch_image(post,folder)
                                state["saved"]+=1
                                state["last_post"]={"id":pid,"url":f"https://danbooru.donmai.us/posts/{pid}","file":path.name,"path":str(path)}
                    cursor=pid; cursors[key]=cursor; persist()
                stop_event.wait(1)
            if stop_event.is_set(): break
            names=", ".join(p["name"] for p in profiles)
            state["message"]=f"프리셋 감시 중 ({names}) · 선택 폴더 파일 {collection_file_count()}장 · 마지막 확인 {time.strftime('%H:%M:%S')}"
            state["updated"]=time.strftime("%Y-%m-%d %H:%M:%S")
            stop_event.wait(interval)
    except HTTPError as e:
        state["message"]=f"Danbooru 응답 오류 {e.code}: {e.reason}. 태그 또는 검색 제한을 확인해 주세요."
    except (URLError,TimeoutError) as e:
        state["message"]=f"Danbooru 연결 실패: {getattr(e,'reason',e)}. 네트워크를 확인해 주세요."
    except Exception as e:
        state["message"]=f"프리셋 감시 중 오류: {e}"
    finally:
        state["running"]=False

def backfill_many(profiles, rating, date_from="", date_to=""):
    limit=100
    try:
        progress=state.setdefault("backfills",{})
        for profile in profiles:
            key=profile_progress_key(profile,rating,date_from,date_to)
            item=progress.setdefault(key,{"page":1,"done":False,"scanned":0})
            if item.get("done"):
                item.update({"page":1,"done":False,"scanned":0})
        state["message"]="선택한 프리셋의 과거 게시물 가져오기를 준비하는 중…"
        while not stop_event.is_set():
            remaining=0
            for profile in profiles:
                if stop_event.is_set(): break
                key=profile_progress_key(profile,rating,date_from,date_to)
                item=progress[key]
                if item.get("done"): continue
                remaining+=1
                positives=profile["positive_tags"]; negatives=profile["negative_tags"]
                anchor=next((t for t in positives if not t.startswith("rating:")),None)
                parts=[anchor] if anchor else []
                if rating!="all": parts.append(f"rating:{rating}")
                query_from=(Date.fromisoformat(date_from)-timedelta(days=1)).isoformat() if date_from else ""
                query_to=(Date.fromisoformat(date_to)+timedelta(days=1)).isoformat() if date_to else ""
                if query_from or query_to: parts.append(f"date:{query_from}..{query_to}")
                parts.append("order:id_desc")
                posts=api_posts(" ".join(parts),limit,item.get("page") or 1)
                posts.sort(key=lambda p:int(p.get("id",0)),reverse=True)
                if not posts:
                    item["done"]=True; persist(); continue
                scanned_before=item.get("scanned",0)
                for post in posts:
                    if stop_event.is_set(): break
                    pid=int(post["id"])
                    if post_in_seoul_date_range(post,date_from,date_to) and post_matches(post,positives,negatives,rating):
                        folder=Path(profile["folder"])
                        existing=next(folder.glob(f"danbooru_{pid}.*"),None) if folder.exists() else None
                        if not existing:
                            if not (post.get("file_url") or post.get("large_file_url")):
                                state["unavailable"]+=1
                            else:
                                path=fetch_image(post,folder)
                                state["saved"]+=1
                                state["last_post"]={"id":pid,"url":f"https://danbooru.donmai.us/posts/{pid}","file":path.name,"path":str(path)}
                    item["scanned"]=item.get("scanned",0)+1
                if stop_event.is_set():
                    item["scanned"]=scanned_before; persist(); break
                oldest=min(int(p["id"]) for p in posts)
                item["page"]=f"b{oldest}"
                if len(posts)<limit: item["done"]=True
                persist()
                state["message"]=f"과거 게시물 가져오는 중 · {profile['name']} 스캔 {item['scanned']}장 · 전체 선택 폴더 {collection_file_count()}장"
                stop_event.wait(1)
            if stop_event.is_set(): break
            if not any(not progress[profile_progress_key(p,rating,date_from,date_to)].get("done") for p in profiles):
                state["message"]=f"선택한 프리셋의 과거 게시물 가져오기 완료 · 전체 선택 폴더 {collection_file_count()}장"
                break
        if stop_event.is_set():
            state["message"]=f"과거 게시물 가져오기 중지됨 · 선택한 프리셋의 진행 위치를 저장했습니다. 다시 시작하면 이어서 진행합니다."
    except HTTPError as e:
        state["message"]=f"Danbooru 응답 오류 {e.code}: {e.reason}. 다시 시작하면 이어서 진행합니다."
    except (URLError,TimeoutError) as e:
        state["message"]=f"Danbooru 연결 실패: {getattr(e,'reason',e)}. 다시 시작하면 이어서 진행합니다."
    except Exception as e:
        state["message"]=f"과거 게시물 가져오기 오류: {e}. 다시 시작하면 이어서 진행합니다."
    finally:
        state["running"]=False

class Handler(BaseHTTPRequestHandler):
    def send_data(self, status, data, mime):
        self.send_response(status); self.send_header("Content-Type",mime); self.send_header("Content-Length",str(len(data))); self.send_header("Cache-Control","no-store"); self.end_headers(); self.wfile.write(data)
    def send_json(self,status,obj): self.send_data(status,json.dumps(obj,ensure_ascii=False).encode(),"application/json; charset=utf-8")
    def do_GET(self):
        u=urlparse(self.path)
        if u.path=="/presets":
            try:
                return self.send_json(200,{"profiles":json.loads(PRESETS.read_text(encoding="utf-8"))})
            except FileNotFoundError:
                return self.send_json(200,{"profiles":None})
            except (OSError,ValueError):
                return self.send_json(500,{"error":"프리셋 파일을 읽을 수 없습니다."})
        if u.path=="/": return self.send_data(200,HTML.read_bytes(),"text/html; charset=utf-8")
        if u.path=="/state": return self.send_json(200,state)
        if u.path=="/files":
            files=[]
            folders=[Path(p) for p in state.get("collection_folders",[]) if p] or [current_dest()]
            for i,folder in enumerate(folders):
                if folder.exists():
                    for p in sorted(folder.iterdir(),key=lambda p:p.name,reverse=True):
                        if p.is_file(): files.append({"name":p.name,"size":p.stat().st_size,"folder_index":i,"folder_name":folder.name})
            files.sort(key=lambda x:x["name"],reverse=True)
            return self.send_json(200,{"folder":" · ".join(str(p) for p in folders),"total_count":len(files),"files":files[:100]})
        if u.path.startswith("/local-file/"):
            name=Path(unquote(u.path[len("/local-file/"):])).name
            folders=[Path(p) for p in state.get("collection_folders",[]) if p] or [current_dest()]
            try: index=int(parse_qs(u.query).get("folder",["0"])[0])
            except (ValueError,TypeError): index=0
            if 0<=index<len(folders):
                target=folders[index]/name
                if target.is_file(): return self.send_data(200,target.read_bytes(),"application/octet-stream")
            return self.send_json(404,{"error":"파일을 찾을 수 없습니다."})
        return self.send_json(404,{"error":"찾을 수 없습니다."})
    def do_POST(self):
        global watch_thread
        try: body=json.loads(self.rfile.read(int(self.headers.get("Content-Length",0)) or 0))
        except ValueError: return self.send_json(400,{"error":"잘못된 요청입니다."})
        if self.path=="/presets":
            profiles=body.get("profiles") if isinstance(body,dict) else None
            if not isinstance(profiles,list) or not profiles or not all(
                isinstance(p,dict) and all(isinstance(p.get(k),str) for k in ("name","positive","negative"))
                and isinstance(p.get("enabled"),bool) for p in profiles
            ):
                return self.send_json(400,{"error":"프리셋 형식을 확인해 주세요."})
            try:
                with guard:
                    if not body.get("migrate") or not PRESETS.exists():
                        temporary=PRESETS.with_suffix(".tmp")
                        temporary.write_text(json.dumps(profiles,ensure_ascii=False,indent=2),encoding="utf-8")
                        temporary.replace(PRESETS)
                    saved=json.loads(PRESETS.read_text(encoding="utf-8"))
                return self.send_json(200,{"profiles":saved})
            except (OSError,ValueError):
                return self.send_json(500,{"error":"프리셋 파일을 저장할 수 없습니다."})
        if self.path=="/start":
            tags=str(body.get("tags","")).strip()
            positives=[str(t).strip().lstrip("-") for t in body.get("positive_tags",[]) if str(t).strip()]
            negatives=[str(t).strip().lstrip("-") for t in body.get("negative_tags",[]) if str(t).strip()]
            incoming=body.get("profiles")
            rating=str(body.get("rating","g")).strip().lower()
            mode=str(body.get("mode","watch"))
            date_from=str(body.get("date_from","")).strip()
            date_to=str(body.get("date_to","")).strip()
            if mode not in ("watch","backfill"): mode="watch"
            if rating not in ("g","s","q","e","all"): rating="g"
            # The rating selector is authoritative; ignore a duplicate exclusion such
            # as -rating:g, which would otherwise reject every safe-rated candidate.
            if rating != "all":
                negatives=[t for t in negatives if t != f"rating:{rating}"]
            if isinstance(incoming,list):
                profiles=[]
                for raw in incoming[:30]:
                    if not isinstance(raw,dict): continue
                    profile_positive=list(dict.fromkeys(str(t).strip().lstrip("-") for t in raw.get("positive_tags",[]) if str(t).strip()))
                    profile_negative=list(dict.fromkeys(str(t).strip().lstrip("-") for t in raw.get("negative_tags",[]) if str(t).strip()))
                    profile_negative=[t for t in profile_negative if rating=="all" or t!=f"rating:{rating}"]
                    if not any(not t.startswith("rating:") for t in profile_positive):
                        return self.send_json(400,{"error":f"{raw.get('name','선택한 프리셋')} 긍정 태그를 확인해 주세요."})
                    profiles.append({"name":safe_folder_name(raw.get("name","태그 조합")),"positive_tags":profile_positive,"negative_tags":profile_negative})
                if not profiles: return self.send_json(400,{"error":"수집할 프리셋을 하나 이상 체크해 주세요."})
            else:
                if not any(not t.startswith("rating:") for t in positives): return self.send_json(400,{"error":"긍정 태그에 일반 태그를 하나 이상 입력해 주세요."})
                profiles=[{"name":safe_folder_name(body.get("folder_name","태그 조합")),"positive_tags":positives,"negative_tags":negatives}]
            try:
                if date_from: Date.fromisoformat(date_from)
                if date_to: Date.fromisoformat(date_to)
                if date_from and date_to and date_from>date_to: raise ValueError("시작일이 종료일보다 늦습니다.")
            except ValueError:
                return self.send_json(400,{"error":"업로드 기간을 확인해 주세요. 날짜는 시작일이 종료일보다 늦을 수 없습니다."})
            user_id=str(body.get("user_id","")).strip()
            if not user_id.isdigit(): return self.send_json(400,{"error":"Danbooru 사용자 ID(숫자)를 입력해 주세요. API 요청의 식별에 사용합니다."})
            folder_name=profiles[0]["name"]
            raw_root=str(body.get("save_root", "")).strip()
            if not raw_root: return self.send_json(400,{"error":"저장할 폴더를 선택하거나 경로를 입력해 주세요."})
            try:
                save_root=Path(raw_root).expanduser().resolve()
                save_root.mkdir(parents=True,exist_ok=True)
                if not save_root.is_dir(): raise OSError("경로가 폴더가 아닙니다.")
            except OSError as e:
                return self.send_json(400,{"error":f"저장 폴더를 사용할 수 없습니다: {e}"})
            try: interval=max(30,min(3600,int(body.get("interval",60))))
            except (ValueError,TypeError): interval=60
            if state["running"]:
                state["message"]="작업을 전환하는 중…"
                stop_event.set()
                if watch_thread is not None: watch_thread.join(timeout=100)
                if watch_thread is not None and watch_thread.is_alive():
                    return self.send_json(409,{"error":"현재 작업의 다운로드가 끝나기를 기다리는 중입니다. 잠시 후 다시 눌러 주세요."})
                state["running"]=False
            for profile in profiles:
                profile["folder"]=str(save_root / safe_folder_name(profile["name"]+" + "+{"g":"안전","s":"민감","q":"주의","e":"노골적","all":"전체"}[rating]))
            state["tags"]=" | ".join(p["name"]+": "+", ".join(p["positive_tags"]) for p in profiles); state["interval"]=interval; state["user_id"]=user_id; state["folder_name"]=folder_name; state["save_root"]=str(save_root); state["collection_folders"]=[p["folder"] for p in profiles]; state["message"]="선택한 프리셋을 준비하는 중…"; state["running"]=True; state["mode"]=mode
            persist()
            stop_event.clear()
            worker=backfill_many if mode=="backfill" else watch_many
            args=(profiles,rating,date_from,date_to) if mode=="backfill" else (profiles,rating,interval)
            watch_thread=Thread(target=worker,args=args,daemon=True); watch_thread.start()
            return self.send_json(200,{"ok":True})
        if self.path=="/stop":
            stop_event.set(); state["message"]="감시를 멈추는 중…"; return self.send_json(200,{"ok":True})
        if self.path=="/browse-folder":
            try:
                selected=choose_folder_dialog(str(body.get("initial", "")))
                return self.send_json(200,{"path":selected})
            except Exception as e:
                return self.send_json(500,{"error":f"폴더 선택 창을 열지 못했습니다: {e}"})
        return self.send_json(404,{"error":"찾을 수 없습니다."})
    def log_message(self,*_): pass

class LocalHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False
    allow_reuse_port = False

    def server_bind(self):
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


if __name__=="__main__":
    load_data()
    for port in (8765, 8766, 8767, 0):
        try:
            server = LocalHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError as error:
            if port == 0 or getattr(error, "winerror", None) not in (10013, 10048):
                print(f"로컬 서버를 시작하지 못했습니다: {error}", file=sys.stderr)
                raise SystemExit(1)
    address = server.server_address
    Thread(target=server.serve_forever,daemon=True).start()
    webbrowser.open(f"http://{address[0]}:{address[1]}")
    print(f"Danbooru 새 이미지 감시 프로그램: http://{address[0]}:{address[1]}")
    print(f"이미지는 프로그램 폴더의 danbooru_downloads 안에 조합별로 저장됩니다.")
    print("종료하려면 Ctrl+C를 누르세요.")
    try:
        while True: time.sleep(1)
    except KeyboardInterrupt:
        server.shutdown()
