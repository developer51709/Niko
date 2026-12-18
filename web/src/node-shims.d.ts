declare const process: {
  stdout: { columns?: number; isTTY?: boolean; write(message: string): boolean };
  env: Record<string, string | undefined>;
};

declare function setImmediate(callback: () => void): void;

interface ImportMeta {
  glob<T>(pattern: string, options: { eager: true; query: string; import: string }): Record<string, T>;
}

declare module "node:fs" {
  const fs: any;
  export default fs;
}

declare module "node:path" {
  const path: any;
  export default path;
}

declare module "node:url" {
  export function fileURLToPath(url: string | URL): string;
}

declare module "node:v8" {
  const v8: { setFlagsFromString(flags: string): void };
  export default v8;
}

declare module "node:vm" {
  const vm: { runInNewContext(code: string): unknown };
  export default vm;
}

declare module "fontkit" {
  export function create(data: Uint8Array): any;
}

declare module "@resvg/resvg-js" {
  type ResvgOptions = {
    fitTo?: { mode: "width" | "height" | "zoom" | "original"; value?: number };
    font?: { fontFiles?: string[]; loadSystemFonts?: boolean };
  };
  type RenderedImage = { asPng(): Uint8Array };
  export class Resvg {
    constructor(svg: string, options?: ResvgOptions);
    render(): RenderedImage;
  }
}

