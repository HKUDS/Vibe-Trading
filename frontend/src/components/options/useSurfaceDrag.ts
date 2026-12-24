import { useRef, type SVGProps } from "react";

export const viewAngle = { min: 10, max: 75 };

export function useSurfaceDrag<T extends { x: number; y: number }>(
  angle: number, rotate: (degrees: number) => void, points: T[], select: (point: T) => void,
): SVGProps<SVGSVGElement> {
  const drag = useRef<{ start: number; angle: number; moved: boolean } | null>(null);
  return {
    onPointerDown(e) {
      if (!e.isPrimary || e.button !== 0) return;
      drag.current = { start: e.clientX, angle, moved: false };
      e.currentTarget.setPointerCapture(e.pointerId);
    },
    onPointerMove(e) {
      if (!drag.current || !e.isPrimary) return;
      const dx = e.clientX - drag.current.start;
      if (Math.abs(dx) > 3) drag.current.moved = true;
      if (drag.current.moved) rotate(Math.max(viewAngle.min, Math.min(viewAngle.max, Math.round(drag.current.angle + dx / 3))));
    },
    onLostPointerCapture() { drag.current = null; },
    onPointerUp(e) {
      if (!e.isPrimary || !drag.current) return;
      const tap = !drag.current.moved;
      drag.current = null;
      const matrix = e.currentTarget.getScreenCTM();
      if (!tap || !matrix || !points.length) return;
      const cursor = new DOMPoint(e.clientX, e.clientY).matrixTransform(matrix.inverse());
      const distance = (p: T) => Math.hypot(p.x - cursor.x, p.y - cursor.y);
      const closest = points.reduce((a, b) => distance(a) < distance(b) ? a : b);
      if (distance(closest) < 24) select(closest);
    },
  };
}
