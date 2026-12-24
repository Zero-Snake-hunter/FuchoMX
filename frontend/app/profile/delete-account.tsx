import React, { useState } from 'react';
import { Text, TextInput, StyleSheet, ScrollView, TouchableOpacity, ActivityIndicator } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useRouter } from 'expo-router';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';
import api from '../lib/api';
import { getApiErrorMessage } from '../lib/apiError';

export default function DeleteAccountScreen() {
  const router = useRouter();
  const { user, logout } = useAuth();
  const { showToast } = useToast();
  const [password, setPassword] = useState('');
  const [errorMsg, setErrorMsg] = useState('');
  const [loading, setLoading] = useState(false);
  const goBack = () => (router.canGoBack() ? router.back() : router.replace('/(tabs)/profile'));

  const handleDelete = async () => {
    if (!password || loading) return;
    setErrorMsg('');
    setLoading(true);
    try {
      await api.post('/api/auth/delete-account', { password }, { timeout: 30000 });
      await logout();
      showToast('success', 'Tu cuenta y tus datos se borraron');
      router.replace('/(auth)/login');
    } catch (error: any) {
      setErrorMsg(getApiErrorMessage(error, 'No se pudo borrar la cuenta. Intenta de nuevo.'));
      setLoading(false);
    }
  };

  return (
    <SafeAreaView style={styles.container}>
      <ScrollView contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
        <TouchableOpacity onPress={goBack} style={styles.back} accessibilityRole="button">
          <Text style={styles.backText}>← Atrás</Text>
        </TouchableOpacity>
        <Text style={styles.title} accessibilityRole="header">Borrar mi cuenta</Text>
        <Text style={styles.body}>
          Se borrará {user?.email ? `la cuenta ${user.email}` : 'tu cuenta'} con todos tus pronósticos, alineaciones,
          puntos y logros. No se puede deshacer.
        </Text>
        <Text style={styles.body}>
          Las ligas que creaste pasan al miembro más antiguo. Si no hay nadie más, también se borran.
        </Text>
        <Text style={styles.label}>Escribe tu contraseña para confirmar</Text>
        <TextInput
          style={styles.input}
          value={password}
          onChangeText={setPassword}
          secureTextEntry
          autoCapitalize="none"
          autoComplete="current-password"
          accessibilityLabel="Contraseña"
        />
        {errorMsg ? <Text style={styles.error}>{errorMsg}</Text> : null}
        <TouchableOpacity
          style={[styles.button, (!password || loading) && styles.buttonDisabled]}
          onPress={handleDelete}
          disabled={!password || loading}
          accessibilityRole="button"
        >
          {loading
            ? <ActivityIndicator color="#FFFFFF" />
            : <Text style={styles.buttonText}>Borrar mi cuenta para siempre</Text>}
        </TouchableOpacity>
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#000000' },
  content: { padding: 24, width: '100%', maxWidth: 560, alignSelf: 'center' },
  back: { alignSelf: 'flex-start', paddingVertical: 12, paddingRight: 24 },
  backText: { color: '#DC143C', fontSize: 16, fontWeight: '600' },
  title: { color: '#FFFFFF', fontSize: 28, fontWeight: 'bold', marginTop: 8, marginBottom: 16 },
  body: { color: '#CCCCCC', fontSize: 15, lineHeight: 22, marginBottom: 12 },
  label: { color: '#FFFFFF', fontSize: 15, fontWeight: '600', marginTop: 16, marginBottom: 8 },
  input: {
    height: 56, borderRadius: 12, borderWidth: 1, borderColor: '#333333', backgroundColor: '#1a1a1a',
    color: '#FFFFFF', fontSize: 16, paddingHorizontal: 16,
  },
  error: { color: '#FF5A6E', fontSize: 14, marginTop: 12 },
  button: {
    minHeight: 56, borderRadius: 12, backgroundColor: '#DC143C', alignItems: 'center', justifyContent: 'center',
    marginTop: 24, paddingHorizontal: 16,
  },
  buttonDisabled: { opacity: 0.5 },
  buttonText: { color: '#FFFFFF', fontSize: 16, fontWeight: 'bold' },
});
