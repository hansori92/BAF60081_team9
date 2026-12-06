import { useEffect, useState } from "react";

// 요청 중 진행 표시만 갱신한다. 응답을 기다리게 하지 않고, 종료·화면 이동 때 타이머를 멈춘다.
export function useRequestSteps(active: boolean, count: number) {
  const [step, setStep] = useState(0);
  useEffect(() => {
    if (!active) return;
    setStep(0);
    const timer = setInterval(() => setStep((s) => Math.min(s + 1, count - 1)), 900);
    return () => clearInterval(timer);
  }, [active, count]);
  return [step, setStep] as const;
}
