import { useEffect, useRef } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";

export interface MapMarkerPoint {
  id: string;
  lat: number;
  lng: number;
  label: string;
  kind: "store" | "driver" | "customer";
}

interface Props {
  markers: MapMarkerPoint[];
  heightClass?: string;
}

const PIN_STYLE: Record<MapMarkerPoint["kind"], { bg: string; emoji: string }> = {
  store: { bg: "#182230", emoji: "🏪" },
  driver: { bg: "#F96302", emoji: "🛵" },
  customer: { bg: "#15803D", emoji: "🏠" },
};

function createMarkerIcon(kind: MapMarkerPoint["kind"]): L.DivIcon {
  const meta = PIN_STYLE[kind];
  return L.divIcon({
    className: "fw-map-pin",
    html: `<div style="width:36px;height:36px;border-radius:999px;background:${meta.bg};color:#fff;border:3px solid #fff;box-shadow:0 4px 12px rgba(24,34,48,0.28);display:flex;align-items:center;justify-content:center;font-size:16px;">${meta.emoji}</div>`,
    iconSize: [36, 36],
    iconAnchor: [18, 18],
  });
}

export function LiveTrackingMap({ markers, heightClass = "h-64" }: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<L.Map | null>(null);
  const layerRef = useRef<L.LayerGroup | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || mapRef.current) return;

    const first = markers[0];
    const center: [number, number] = first ? [first.lat, first.lng] : [30.0444, 31.2357];
    const map = L.map(el, { zoomControl: true, attributionControl: true }).setView(center, 13);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap",
      maxZoom: 19,
    }).addTo(map);
    layerRef.current = L.layerGroup().addTo(map);
    mapRef.current = map;

    return () => {
      map.remove();
      mapRef.current = null;
      layerRef.current = null;
    };
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    const layer = layerRef.current;
    if (!map || !layer) return;

    layer.clearLayers();
    const valid = markers.filter(
      (m) => Number.isFinite(m.lat) && Number.isFinite(m.lng) && Math.abs(m.lat) <= 90 && Math.abs(m.lng) <= 180,
    );
    if (valid.length === 0) return;

    const bounds: [number, number][] = [];
    for (const m of valid) {
      L.marker([m.lat, m.lng], { icon: createMarkerIcon(m.kind) })
        .bindPopup(`<div dir="auto" style="font-weight:700;font-size:12px;">${m.label}</div>`)
        .addTo(layer);
      bounds.push([m.lat, m.lng]);
    }
    if (bounds.length === 1) {
      map.setView(bounds[0], 14);
    } else {
      map.fitBounds(bounds, { padding: [40, 40], maxZoom: 16 });
    }
  }, [markers]);

  return (
    <div className={`relative w-full overflow-hidden rounded-2xl border bg-canvas ${heightClass}`}>
      <div ref={containerRef} className="h-full w-full" style={{ zIndex: 1 }} />
    </div>
  );
}
