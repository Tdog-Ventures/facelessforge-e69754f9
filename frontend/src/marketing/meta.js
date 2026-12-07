import { useEffect } from "react";

export function usePageMeta(title, description) {
  useEffect(() => {
    const previousTitle = document.title;
    document.title = title;
    const tag = document.querySelector('meta[name="description"]');
    const previousDescription = tag ? tag.getAttribute("content") : null;
    if (tag && description) tag.setAttribute("content", description);
    return () => {
      document.title = previousTitle;
      if (tag && previousDescription != null) tag.setAttribute("content", previousDescription);
    };
  }, [title, description]);
}
