import { useLayoutEffect, useRef, useState } from "react";

/**
 * B39: включение бегущей строки для переполнившегося имени. Меряется ШИРИНА
 * ПЕРВОЙ КОПИИ текста (innerRef) против контейнера (outerRef) — сам трек
 * в режиме marquee содержит две копии, мерить его scrollWidth нельзя:
 * получилась бы залипшая двойная ширина и marquee никогда бы не выключился.
 */
export function useMarquee(text: string) {
  const outerRef = useRef<HTMLSpanElement>(null);
  const innerRef = useRef<HTMLSpanElement>(null);
  const [overflowing, setOverflowing] = useState(false);
  useLayoutEffect(() => {
    const outer = outerRef.current;
    const inner = innerRef.current;
    if (!outer || !inner) return;
    const measure = () => setOverflowing(inner.offsetWidth > outer.clientWidth + 1);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(outer);
    return () => ro.disconnect();
  }, [text]);
  return { outerRef, innerRef, overflowing };
}
