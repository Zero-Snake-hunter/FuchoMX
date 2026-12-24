import React from 'react';
import { View, Text, StyleSheet, ScrollView, TouchableOpacity } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useRouter } from 'expo-router';

const SECTIONS: { title: string; items: string[] }[] = [
  {
    title: 'Quién es responsable',
    items: [
      'Distrito Digital, en Aguascalientes, México, opera FuchoMX y es responsable de tus datos personales.',
      'Contacto: contacto@distrito.digital',
    ],
  },
  {
    title: 'Qué datos guardamos',
    items: [
      'Tu correo y el apodo o nombre que elijas.',
      'Tu contraseña cifrada: nadie, ni nosotros, puede leerla.',
      'Lo que haces en el juego: pronósticos, alineaciones, ligas, puntos y logros.',
      'Si activas las notificaciones en el celular, el identificador para enviártelas.',
      'Tu dirección IP, por alrededor de una hora, para frenar intentos de acceso indebidos.',
    ],
  },
  {
    title: 'Para qué los usamos',
    items: [
      'Para que puedas entrar, jugar, competir en ligas y recuperar tu contraseña.',
      'Para avisarte de las jornadas, si activaste las notificaciones.',
      'Para proteger las cuentas.',
    ],
  },
  {
    title: 'Qué ven los demás',
    items: [
      'Tu apodo, el nombre de tu equipo y tus puntos aparecen en las tablas, que son públicas.',
      'Tu correo, tus pronósticos y tu alineación no se muestran a otros jugadores.',
    ],
  },
  {
    title: 'Con quién se comparten',
    items: [
      'Con los servicios que hacen funcionar la app: Render, MongoDB Atlas, Cloudflare, Resend (correos), Expo (notificaciones) y Google Fonts (tipografías). Pueden procesar datos fuera de México.',
      'No vendemos tus datos ni los entregamos a patrocinadores.',
    ],
  },
  {
    title: 'Tus derechos',
    items: [
      'Puedes borrar tu cuenta y tus datos cuando quieras en Perfil → Borrar mi cuenta. No se puede deshacer.',
      'También puedes pedir acceso, corrección, cancelación u oponerte al uso de tus datos escribiendo a contacto@distrito.digital desde el correo de tu cuenta.',
    ],
  },
  {
    title: 'En tu dispositivo',
    items: ['Guardamos tu sesión en el navegador o celular para que no tengas que entrar cada vez. Se borra al cerrar sesión.'],
  },
  {
    title: 'Cambios',
    items: ['Si este aviso cambia, publicaremos la nueva versión en esta misma página.'],
  },
];

export default function PrivacyScreen() {
  const router = useRouter();
  const goBack = () => (router.canGoBack() ? router.back() : router.replace('/'));

  return (
    <SafeAreaView style={styles.container}>
      <ScrollView contentContainerStyle={styles.content}>
        <TouchableOpacity onPress={goBack} style={styles.back} accessibilityRole="button">
          <Text style={styles.backText}>← Atrás</Text>
        </TouchableOpacity>
        <Text style={styles.title} accessibilityRole="header">Aviso de privacidad</Text>
        <Text style={styles.updated}>Última actualización: 23 de diciembre de 2026</Text>
        {SECTIONS.map((section) => (
          <View key={section.title} style={styles.section}>
            <Text style={styles.sectionTitle}>{section.title}</Text>
            {section.items.map((item) => (
              <Text key={item} style={styles.item}>{item}</Text>
            ))}
          </View>
        ))}
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#000000' },
  content: { padding: 24, paddingBottom: 48, width: '100%', maxWidth: 720, alignSelf: 'center' },
  back: { alignSelf: 'flex-start', paddingVertical: 12, paddingRight: 24 },
  backText: { color: '#DC143C', fontSize: 16, fontWeight: '600' },
  title: { color: '#FFFFFF', fontSize: 28, fontWeight: 'bold', marginTop: 8 },
  updated: { color: '#999999', fontSize: 13, marginTop: 6 },
  section: { marginTop: 28 },
  sectionTitle: { color: '#FFFFFF', fontSize: 18, fontWeight: 'bold', marginBottom: 8 },
  item: { color: '#CCCCCC', fontSize: 15, lineHeight: 22, marginBottom: 8 },
});
