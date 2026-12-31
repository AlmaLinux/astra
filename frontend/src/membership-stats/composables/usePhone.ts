import { onBeforeUnmount, ref, type Ref } from "vue";

/** Whether the window is as narrow as a phone's, following rotations and resizes. */
export function usePhone(): Ref<boolean> {
  const query = window.matchMedia("(max-width: 767.98px)");
  const phone = ref(query.matches);
  const follow = (event: MediaQueryListEvent): void => {
    phone.value = event.matches;
  };
  query.addEventListener("change", follow);
  onBeforeUnmount(() => query.removeEventListener("change", follow));
  return phone;
}
