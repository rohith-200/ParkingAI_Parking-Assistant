/**
 * Day-1 phone check for Parking AI.
 * Proves three things before you build real screens:
 *   1. your phone can reach the FastAPI backend on your laptop,
 *   2. location permission + GPS work,
 *   3. the backend sees MySQL / Nebius / DataSF config.
 *
 * Copy this file over mobile/App.tsx after creating the Expo app (see README).
 */
import { useState } from "react";
import { ActivityIndicator, Button, ScrollView, StyleSheet, Text, TextInput, View } from "react-native";
import * as Location from "expo-location";

// Replace with your laptop's Wi-Fi IP (README step 6). NOT localhost: on the phone that means the phone.
const DEFAULT_API = "http://192.168.1.10:8000";

export default function App() {
  const [api, setApi] = useState(DEFAULT_API);
  const [health, setHealth] = useState<string>("");
  const [gps, setGps] = useState<string>("");
  const [busy, setBusy] = useState(false);

  async function pingBackend() {
    setBusy(true);
    setHealth("");
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 8000);
      const res = await fetch(`${api.replace(/\/$/, "")}/health`, { signal: controller.signal });
      clearTimeout(timer);
      setHealth(JSON.stringify(await res.json(), null, 2));
    } catch (e: any) {
      setHealth(`FAILED: ${e?.message ?? e}\n\nCheck: same Wi-Fi? uvicorn started with --host 0.0.0.0? firewall?`);
    } finally {
      setBusy(false);
    }
  }

  async function readGps() {
    const { status } = await Location.requestForegroundPermissionsAsync();
    if (status !== "granted") {
      setGps("Location permission denied");
      return;
    }
    const pos = await Location.getCurrentPositionAsync({ accuracy: Location.Accuracy.High });
    const { latitude, longitude, accuracy, heading } = pos.coords;
    setGps(`lat ${latitude.toFixed(6)}, lng ${longitude.toFixed(6)}\naccuracy ±${accuracy?.toFixed(0)} m, heading ${heading ?? "n/a"}`);
  }

  return (
    <ScrollView contentContainerStyle={styles.container}>
      <Text style={styles.title}>Parking AI · setup check</Text>

      <Text style={styles.label}>Backend URL</Text>
      <TextInput style={styles.input} value={api} onChangeText={setApi} autoCapitalize="none" autoCorrect={false} />
      <Button title="Ping /health" onPress={pingBackend} />
      {busy && <ActivityIndicator style={{ marginTop: 8 }} />}
      {!!health && <Text style={styles.mono}>{health}</Text>}

      <View style={{ height: 24 }} />
      <Button title="Read GPS" onPress={readGps} />
      {!!gps && <Text style={styles.mono}>{gps}</Text>}
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  container: { padding: 24, paddingTop: 64, backgroundColor: "#F5F7FA", flexGrow: 1 },
  title: { fontSize: 22, fontWeight: "700", color: "#0F1F3D", marginBottom: 24 },
  label: { fontSize: 12, color: "#0F1F3D", marginBottom: 4 },
  input: { borderWidth: 1, borderColor: "#00B4D8", borderRadius: 8, padding: 10, marginBottom: 12, backgroundColor: "#fff" },
  mono: { fontFamily: "Courier", fontSize: 12, marginTop: 12, color: "#0F1F3D" },
});
