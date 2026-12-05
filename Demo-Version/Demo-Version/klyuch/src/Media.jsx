import { useEffect, useRef, useState } from "react";

// The adapter owns the player element. React owns its host, captions and fallback.
export function Media({ id, children, onReady, className = "" }) {
  const host = useRef(null);
  const [asset, setAsset] = useState(null);
  useEffect(() => {
    let active = true;
    let element;
    const clear = () => {
      setAsset(null);
      onReady?.(false);
    };
    clear();
    window.KlyuchMedia?.prepare(id).then((result) => {
      if (!active || !result) return;
      element = result.element;
      host.current.replaceChildren(element);
      element.addEventListener("error", clear);
      setAsset(result);
      onReady?.(true);
    });
    return () => {
      active = false;
      if (element) {
        element.removeEventListener("error", clear);
        element.pause?.();
        element.remove();
      }
    };
  }, [id, onReady]);
  return (
    <div className={className} data-asset={id} hidden={!asset && !children}>
      <figure className="approved-media" hidden={!asset}>
        <div ref={host} />
        <figcaption>{asset?.caption}</figcaption>
        {asset?.transcript && <p>{asset.transcript}</p>}
      </figure>
      {!asset && children}
    </div>
  );
}
