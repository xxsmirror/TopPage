import MainView from "./components/MainView";
import PinView from "./components/PinView";

export default function App() {
  const pinParam = new URLSearchParams(window.location.search).get("pin");
  const pinId = pinParam ? Number(pinParam) : Number.NaN;
  if (Number.isInteger(pinId) && pinId > 0) {
    return <PinView noteId={pinId} />;
  }
  return <MainView />;
}
