// 찜한 행사(후보 바구니). 서버 없이 이 브라우저에만 기억한다.
// 친구에게 보낼 때는 행사 번호를 주소(#pick-12-34-56)에 담는다. 서버에 아무것도 저장하지 않는다.
import { useSyncExternalStore } from "react";

const KEY = "gachi.shortlist";
export const MAX_PICKS = 5;

let ids: number[] = read();
const listeners = new Set<() => void>();

function read(): number[] {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) || "[]");
    return Array.isArray(v) ? v.filter((n) => Number.isInteger(n)).slice(0, MAX_PICKS) : [];
  } catch {
    return [];
  }
}

function write(next: number[]) {
  ids = next;
  try {
    localStorage.setItem(KEY, JSON.stringify(next));
  } catch {
    // 저장소를 못 쓰는 브라우저(사생활 보호 모드 등)는 이번 접속 동안만 기억한다
  }
  listeners.forEach((f) => f());
}

function subscribe(f: () => void) {
  listeners.add(f);
  return () => listeners.delete(f);
}

export function useShortlist(): number[] {
  return useSyncExternalStore(subscribe, () => ids);
}

// 담기/빼기. 가득 찼으면 false
export function togglePick(id: number): boolean {
  if (ids.includes(id)) {
    write(ids.filter((x) => x !== id));
    return true;
  }
  if (ids.length >= MAX_PICKS) return false;
  write([...ids, id]);
  return true;
}

export function removePick(id: number) {
  write(ids.filter((x) => x !== id));
}

export function clearPicks() {
  write([]);
}

// 친구가 보낸 후보를 내 바구니에 합친다 (넘치는 것은 버린다)
export function addPicks(more: number[]) {
  write(Array.from(new Set([...ids, ...more])).slice(0, MAX_PICKS));
}

export function pickHash(list: number[]) {
  return `#pick-${list.join("-")}`;
}

export function pickUrl(list: number[]) {
  return `${location.origin}${location.pathname}${pickHash(list)}`;
}

// 공유: 폰이면 카톡 같은 공유 창, 아니면 주소 복사. 성공 방식을 돌려준다
export async function shareText(title: string, text: string, url?: string): Promise<"shared" | "copied" | "failed"> {
  if (navigator.share) {
    try {
      await navigator.share(url ? { title, text, url } : { title, text });
      return "shared";
    } catch (e) {
      if ((e as Error)?.name === "AbortError") return "failed";
    }
  }
  try {
    await navigator.clipboard.writeText(url ? `${text}\n${url}` : text);
    return "copied";
  } catch {
    return "failed";
  }
}
