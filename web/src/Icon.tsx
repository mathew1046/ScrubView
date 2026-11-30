const paths = {
  scan: "M3 8V3h5m8 0h5v5m0 8v5h-5M8 21H3v-5m5-4h8m-4-4v8",
  stack: "m12 3 9 5-9 5-9-5z M3 12l9 5 9-5M3 16l9 5 9-5",
  cube: "m12 2.8 8.6 4.7v9L12 21.2l-8.6-4.7v-9zM3.4 7.5l8.6 4.7 8.6-4.7M12 12.2v9",
  voice: "M3 10v4m4-8v12m5-16v20m5-17v14m4-9v4",
  report: "M6 3h8l4 4v14H6z M14 3v5h4 M9 12h6m-6 4h4",
  restore: "M3 10a8 8 0 1 1 1 7 M3 4v6h6",
  check: "m4 12 5 5 11-11",
  enter: "M19 5v8H5m5-5-5 5 5 5",
  arrow: "M4 12h15m-6-6 6 6-6 6",
  bookmark: "M6 3h12v18l-6-4-6 4z",
};

export function Icon({ name }: { name: keyof typeof paths }) {
  return (
    <svg className="ui-icon" width="18" height="18" viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"
      aria-hidden="true" focusable="false">
      <path d={paths[name]} />
    </svg>
  );
}
