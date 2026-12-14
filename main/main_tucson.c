#ifdef TUCSON_SIMULATOR_MAIN

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "app_setup.h"
#include "app_stats_ui.h"
#include "can_services.h"
#include "esp_err.h"
#include "esp_log.h"
#include "nvs_flash.h"
#include "secrets.h"

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#define TUCSON_SIM_PERIOD_MS 10
#define TUCSON_SIM_NODE1 1
#define TUCSON_SIM_NODE2 0
#define TUCSON_CRC16_POLYNOMIAL 0x1021U
#define TUCSON_CRC16_INITIAL 0xFFFFU

static const char *TAG = "tucson_sim";

static const app_setup_can_config_t can_config = {
    .node1 = {
        .arbitration_bitrate = 500000,
        .data_bitrate = 2000000,
        .mode = CAN_MODE_FD,
        .listen_only = false,
    },
    .node2 = {
        .arbitration_bitrate = 500000,
        .data_bitrate = 2000000,
        .mode = CAN_MODE_FD,
        .listen_only = false,
    },
};

typedef struct {
    uint32_t speed_kph;
    uint32_t steering_degrees;
    uint8_t gear;
    uint8_t accelerator;
    uint8_t cycle;
    bool left_blinker;
    bool right_blinker;
    bool driver_door_open;
    bool driver_belt_latched;
} tucson_sim_state_t;

static uint8_t tucson_dlc_code(size_t payload_length)
{
    switch (payload_length) {
        case 0:
        case 1:
        case 2:
        case 3:
        case 4:
        case 5:
        case 6:
        case 7:
        case 8:
            return (uint8_t)payload_length;
        case 12:
            return 9;
        case 16:
            return 10;
        case 20:
            return 11;
        case 24:
            return 12;
        case 32:
            return 13;
        case 48:
            return 14;
        case 64:
            return 15;
        default:
            return 0;
    }
}

static void set_little_endian(uint8_t *data, uint32_t start_bit,
                              uint8_t bit_length, uint32_t value)
{
    for (uint8_t bit = 0; bit < bit_length; ++bit) {
        if (value & (1U << bit)) {
            data[(start_bit + bit) / 8] |= (uint8_t)(1U << ((start_bit + bit) % 8));
        }
    }
}

static void update_common_fields(uint8_t *data, uint8_t counter)
{
    set_little_endian(data, 16, 8, counter);
}

static uint16_t tucson_crc16(const uint8_t *data, size_t length)
{
    uint16_t crc = (uint16_t)TUCSON_CRC16_INITIAL;

    for (size_t index = 2; index < length; ++index) {
        crc ^= (uint16_t)((uint16_t)data[index] << 8);
        for (uint8_t bit = 0; bit < 8; ++bit) {
            crc = (crc & 0x8000U)
                      ? (uint16_t)((crc << 1) ^ TUCSON_CRC16_POLYNOMIAL)
                      : (uint16_t)(crc << 1);
        }
    }

    return crc;
}

static void update_checksum(uint8_t *data, size_t length)
{
    set_little_endian(data, 0, 16, tucson_crc16(data, length));
}

static esp_err_t tucson_transmit(uint32_t can_id, uint8_t *payload,
                                 size_t payload_length)
{
    esp_err_t result = ESP_OK;
    const twai_frame_t frame = {
        .header = {
            .id = can_id,
            .ide = 0,
            .fdf = payload_length > 8,
            .brs = payload_length > 8,
            .esi = 0,
            .dlc = tucson_dlc_code(payload_length),
        },
        .buffer = payload,
        .buffer_len = payload_length,
    };

    if (TUCSON_SIM_NODE1) {
        esp_err_t node1_result = twai_mgr_async_transmit(
            can_services_get_node(1), &frame, pdMS_TO_TICKS(20));
        if (node1_result == ESP_OK) {
            app_stats_inc_tx_node1();
            app_stats_inc_gen_tx_ok();
        } else {
            result = node1_result;
        }
    }

    if (TUCSON_SIM_NODE2) {
        esp_err_t node2_result = twai_mgr_async_transmit(
            can_services_get_node(2), &frame, pdMS_TO_TICKS(20));
        if (node2_result == ESP_OK) {
            app_stats_inc_tx_node2();
            app_stats_inc_gen_tx_ok();
        } else {
            result = node2_result;
        }
    }

    return result;
}

static esp_err_t send_accelerator(const tucson_sim_state_t *state)
{
    uint8_t data[32] = {0};
    update_common_fields(data, state->cycle);
    set_little_endian(data, 40, 8, state->accelerator);
    set_little_endian(data, 192, 3, state->gear);
    update_checksum(data, sizeof(data));
    return tucson_transmit(0x035, data, sizeof(data));
}

static esp_err_t send_wheel_speeds(const tucson_sim_state_t *state)
{
    uint8_t data[24] = {0};
    uint32_t raw_speed = state->speed_kph * 32U;
    update_common_fields(data, state->cycle);
    data[7] |= 0x01;
    set_little_endian(data, 64, 14, raw_speed);
    set_little_endian(data, 80, 14, raw_speed);
    set_little_endian(data, 96, 14, raw_speed);
    set_little_endian(data, 112, 14, raw_speed);
    update_checksum(data, sizeof(data));
    return tucson_transmit(0x0A0, data, sizeof(data));
}

static esp_err_t send_steering(const tucson_sim_state_t *state)
{
    uint8_t data[16] = {0};
    int16_t steering_raw = (int16_t)(state->steering_degrees * 10U);
    update_common_fields(data, state->cycle);
    set_little_endian(data, 24, 16, (uint16_t)steering_raw);
    set_little_endian(data, 40, 8, 32);
    update_checksum(data, sizeof(data));
    return tucson_transmit(0x125, data, sizeof(data));
}

static esp_err_t send_gear_shifter(const tucson_sim_state_t *state)
{
    uint8_t data[16] = {0};
    update_common_fields(data, state->cycle);
    set_little_endian(data, 64, 3, state->gear);
    update_checksum(data, sizeof(data));
    return tucson_transmit(0x130, data, sizeof(data));
}

static esp_err_t send_esp_status(const tucson_sim_state_t *state)
{
    uint8_t data[32] = {0};
    update_common_fields(data, state->cycle);
    set_little_endian(data, 42, 3, 0);
    set_little_endian(data, 128, 10, 0);
    set_little_endian(data, 148, 1, 0);
    update_checksum(data, sizeof(data));
    return tucson_transmit(0x060, data, sizeof(data));
}

static esp_err_t send_scc_control(const tucson_sim_state_t *state)
{
    uint8_t data[32] = {0};
    update_common_fields(data, state->cycle);
    set_little_endian(data, 24, 11, 80);
    set_little_endian(data, 35, 9, 164);
    set_little_endian(data, 64, 2, 0);
    set_little_endian(data, 66, 1, 1);
    set_little_endian(data, 68, 3, 1);
    set_little_endian(data, 88, 3, 2);
    data[12] = (uint8_t)state->speed_kph;
    set_little_endian(data, 108, 3, 0);
    set_little_endian(data, 128, 11, 1023);
    set_little_endian(data, 176, 3, 0);
    update_checksum(data, sizeof(data));
    return tucson_transmit(0x1A0, data, sizeof(data));
}

static esp_err_t send_blinkers(const tucson_sim_state_t *state)
{
    uint8_t stalk_data[8] = {0};
    uint8_t lamps_data[8] = {0};

    stalk_data[1] = (uint8_t)(state->cycle & 0x0F);
    if (state->left_blinker) {
        stalk_data[3] |= 0x40;
        lamps_data[2] |= 0x10;
        lamps_data[7] |= 0x08;
    }
    if (state->right_blinker) {
        stalk_data[4] |= 0x01;
        lamps_data[2] |= 0x40;
        lamps_data[7] |= 0x20;
    }

    esp_err_t result = tucson_transmit(0x3C1, stalk_data, sizeof(stalk_data));
    esp_err_t lamps_result = tucson_transmit(
        0x413, lamps_data, sizeof(lamps_data));
    return result == ESP_OK ? lamps_result : result;
}

static esp_err_t send_doors(const tucson_sim_state_t *state)
{
    uint8_t data[8] = {0};
    data[1] = (uint8_t)(state->cycle & 0x0F);
    if (state->driver_door_open) {
        data[3] |= 0x01;
    }
    if (state->driver_belt_latched) {
        data[5] |= 0x04;
    }
    return tucson_transmit(0x411, data, sizeof(data));
}

static esp_err_t send_drive_mode(const tucson_sim_state_t *state)
{
    uint8_t data[8] = {0};
    set_little_endian(data, 0, 16, 61611U);
    set_little_endian(data, 28, 3, 1);
    (void)state;
    return tucson_transmit(0x478, data, sizeof(data));
}

static esp_err_t send_cluster_info(const tucson_sim_state_t *state)
{
    uint8_t data[8] = {0};
    set_little_endian(data, 0, 1, 0);
    (void)state;
    return tucson_transmit(0x4D8, data, sizeof(data));
}

static void advance_simulation(tucson_sim_state_t *state, uint32_t tick)
{
    uint32_t speed_phase = tick % 1200;
    state->speed_kph = speed_phase <= 600 ? speed_phase / 10U
                                          : (1200U - speed_phase) / 10U;
    state->steering_degrees = (tick % 360) < 180
                                  ? (tick % 180) / 6U
                                  : (180U - (tick % 180)) / 6U;
    state->accelerator = (uint8_t)(30U + state->speed_kph);
    state->gear = state->speed_kph == 0 ? 1 : 3;
    state->cycle = (uint8_t)(state->cycle + 1U);
    state->left_blinker = (tick / 70U) % 4U == 1U && (tick % 70U) < 50U;
    state->right_blinker = (tick / 70U) % 4U == 3U && (tick % 70U) < 50U;
    state->driver_door_open = state->speed_kph == 0 && (tick % 600U) < 80U;
    state->driver_belt_latched = state->speed_kph != 0 || (tick % 600U) >= 40U;
}

static void tucson_simulation_task(void *argument)
{
    (void)argument;
    tucson_sim_state_t state = {
        .gear = 1,
        .driver_belt_latched = true,
    };
    uint32_t tick = 0;

    vTaskDelay(pdMS_TO_TICKS(1000));
    ESP_LOGI(TAG, "Hyundai Tucson R130 CAN-FD simulation started");
    TickType_t last_wake = xTaskGetTickCount();

    while (true) {
        advance_simulation(&state, tick);

        if (send_wheel_speeds(&state) != ESP_OK ||
            send_steering(&state) != ESP_OK ||
            send_accelerator(&state) != ESP_OK ||
            send_gear_shifter(&state) != ESP_OK) {
            ESP_LOGD(TAG, "One or more fast simulation frames were not queued");
        }

        if (tick % 2U == 0U) {
            send_esp_status(&state);
            send_scc_control(&state);
        }
        if (tick % 5U == 0U) {
            send_blinkers(&state);
            send_doors(&state);
            send_drive_mode(&state);
        }
        if (tick % 100U == 0U) {
            send_cluster_info(&state);
        }

        ++tick;
        vTaskDelayUntil(&last_wake, pdMS_TO_TICKS(TUCSON_SIM_PERIOD_MS));
    }
}

void app_main(void)
{
    vTaskDelay(pdMS_TO_TICKS(1000));
    ESP_ERROR_CHECK(nvs_flash_init());
    esp_log_level_set("esp_twai", ESP_LOG_WARN);
    ESP_ERROR_CHECK(app_setup_init(WIFI_SSID, WIFI_PASS, &can_config));
    ESP_ERROR_CHECK(can_services_reconfigure_node(
        1, 500000, 2000000, false));

    BaseType_t created = xTaskCreate(
        tucson_simulation_task,
        "tucson_sim",
        4096,
        NULL,
        3,
        NULL);
    ESP_ERROR_CHECK(created == pdPASS ? ESP_OK : ESP_ERR_NO_MEM);
}

#endif
