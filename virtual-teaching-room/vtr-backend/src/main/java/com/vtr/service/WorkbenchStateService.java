package com.vtr.service;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.vtr.common.exception.BusinessException;
import com.vtr.dto.WorkbenchStateDTO;
import com.vtr.dto.WorkbenchStateSaveDTO;
import com.vtr.entity.TeacherWorkbenchState;
import com.vtr.repository.TeacherWorkbenchStateRepository;
import lombok.Getter;
import lombok.RequiredArgsConstructor;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.Objects;
import java.util.function.Function;

/**
 * 教师工作台状态读写。
 *
 * <p>写入使用乐观锁：客户端必须带上自己读到的 {@code version}，
 * 与服务端不一致时返回 409，由前端重新拉取后再保存，避免两个窗口互相覆盖。</p>
 *
 * <p>{@code state_json} 仍是工作台 UI 的唯一真相源。每次整份保存、以及每个结构化写接口，
 * 都会在同一事务里调用 {@link WorkbenchClassService#syncFromState} 重建班级/学生镜像表。</p>
 */
@Service
@RequiredArgsConstructor
public class WorkbenchStateService {

    /** 单份状态的上限：3 个班 × 50 人 × 一学期的实测数据量在 1–5MB。 */
    private static final int MAX_STATE_BYTES = 8 * 1024 * 1024;

    private static final DateTimeFormatter TIME_FORMAT = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss");

    private final TeacherWorkbenchStateRepository repository;
    private final ObjectMapper objectMapper;

    /**
     * 用 ObjectProvider 断开「状态服务 ↔ 班级镜像服务」的构造期循环：
     * 状态保存需要 sync，结构化写又需要经过状态服务的同一把锁。
     */
    private final ObjectProvider<WorkbenchClassService> workbenchClassServiceProvider;

    @Transactional(readOnly = true)
    public WorkbenchStateDTO get(Long teacherId) {
        return repository.findByTeacherId(teacherId)
                .map(this::toDTO)
                .orElseGet(this::emptyDTO);
    }

    /** 给班级镜像服务做 lazy 回填用：只读拿原始 JSON，不做任何解析转换。 */
    @Transactional(readOnly = true)
    public String rawStateJson(Long teacherId) {
        return repository.findByTeacherId(teacherId)
                .map(TeacherWorkbenchState::getStateJson)
                .orElse(null);
    }

    @Transactional
    public WorkbenchStateDTO save(Long teacherId, WorkbenchStateSaveDTO dto) {
        if (dto.getState() == null || !dto.getState().isObject()) {
            throw new BusinessException(400, "工作台状态必须是一个 JSON 对象");
        }

        String json = writeJson(dto.getState());
        checkSize(json);

        TeacherWorkbenchState entity = repository.findByTeacherId(teacherId).orElse(null);
        if (entity == null) {
            if (dto.getVersion() != null && dto.getVersion() > 0) {
                throw new BusinessException(409, "云端还没有这份工作台数据，请刷新后重新保存");
            }
            entity = new TeacherWorkbenchState();
            entity.setTeacherId(teacherId);
            entity.setVersion(0);
            entity.setCreatedAt(LocalDateTime.now());
            if (dto.getMigratedFrom() != null && !dto.getMigratedFrom().isBlank()) {
                entity.setMigratedFrom(dto.getMigratedFrom());
            }
        } else if (!Objects.equals(dto.getVersion(), entity.getVersion())) {
            // 客户端版本落后（或没带版本）：拒绝覆盖，让前端重新拉取。
            throw new BusinessException(409, "工作台数据已在其他窗口更新（服务端版本 " + entity.getVersion()
                    + "），请刷新后再保存");
        }

        entity.setStateJson(json);
        entity.setVersion(entity.getVersion() + 1);
        entity.setSchemaVer(dto.getSchemaVer() != null ? dto.getSchemaVer() : 2);
        entity.setUpdatedAt(LocalDateTime.now());
        repository.save(entity);

        // 同一事务：整份状态落库后，全量重建班级/学生镜像表。
        workbenchClassServiceProvider.getObject().syncFromState(teacherId, json);
        return toDTO(entity);
    }

    /**
     * 结构化写接口的统一入口：先锁行、再改 state_json 片段、+1 version、最后重建镜像表。
     *
     * <p>和 {@link #save} 共用同一张表、同一个 {@code version} 计数：
     * 传了 expectedVersion 就按乐观锁校验；没传（Agent 工具）也会拿到行级写锁，
     * 不会出现「无锁改 JSON」的第二条路径。</p>
     */
    @Transactional
    public <T> StateMutation<T> mutateState(Long teacherId, Integer expectedVersion,
                                            Function<ObjectNode, T> mutator) {
        TeacherWorkbenchState entity = repository.findByTeacherIdForUpdate(teacherId).orElse(null);
        if (entity == null) {
            if (expectedVersion != null && expectedVersion > 0) {
                throw new BusinessException(409, "云端还没有这份工作台数据，请刷新后重新保存");
            }
            entity = new TeacherWorkbenchState();
            entity.setTeacherId(teacherId);
            entity.setVersion(0);
            entity.setStateJson("{}");
            entity.setCreatedAt(LocalDateTime.now());
        } else if (expectedVersion != null && !Objects.equals(expectedVersion, entity.getVersion())) {
            throw new BusinessException(409, "工作台数据已在其他窗口更新（服务端版本 " + entity.getVersion()
                    + "），请刷新后再保存");
        }

        ObjectNode root = readObject(entity.getStateJson());
        // Agent 结构化写入（建班 / 加学生）会先生成一份最小 state。
        // 工作台前端 adopt() 要求 settings.onboarded=true，否则会退回"首次使用"引导页，
        // 用户就会以为 Agent 写的班级不存在。这里补上前端认识的最小标记。
        JsonNode settingsNode = root.get("settings");
        ObjectNode settings = settingsNode instanceof ObjectNode
                ? (ObjectNode) settingsNode
                : objectMapper.createObjectNode();
        if (!settings.has("onboarded")) {
            settings.put("onboarded", true);
        }
        root.set("settings", settings);
        T value = mutator.apply(root);
        String json = writeJson(root);
        checkSize(json);

        entity.setStateJson(json);
        entity.setVersion(entity.getVersion() + 1);
        entity.setUpdatedAt(LocalDateTime.now());
        repository.save(entity);

        workbenchClassServiceProvider.getObject().syncFromState(teacherId, json);
        return new StateMutation<>(value, entity.getVersion(), entity.getUpdatedAt());
    }

    private ObjectNode readObject(String json) {
        if (json == null || json.isBlank()) {
            return objectMapper.createObjectNode();
        }
        try {
            JsonNode node = objectMapper.readTree(json);
            if (node instanceof ObjectNode) {
                return (ObjectNode) node;
            }
            throw new BusinessException(409, "工作台数据格式异常，请刷新后再试");
        } catch (JsonProcessingException e) {
            throw new BusinessException(409, "工作台数据解析失败，请刷新后再试");
        }
    }

    private void checkSize(String json) {
        int bytes = json.getBytes(StandardCharsets.UTF_8).length;
        if (bytes > MAX_STATE_BYTES) {
            throw new BusinessException(413, "工作台数据已达到 " + (bytes / 1024 / 1024)
                    + "MB，超过单份 8MB 上限；请先在设置里导出备份并清理旧数据");
        }
    }

    private WorkbenchStateDTO emptyDTO() {
        WorkbenchStateDTO dto = new WorkbenchStateDTO();
        dto.setState(null);
        dto.setVersion(0);
        dto.setSchemaVer(2);
        return dto;
    }

    private WorkbenchStateDTO toDTO(TeacherWorkbenchState entity) {
        WorkbenchStateDTO dto = new WorkbenchStateDTO();
        dto.setVersion(entity.getVersion());
        dto.setSchemaVer(entity.getSchemaVer());
        dto.setUpdatedAt(entity.getUpdatedAt() == null ? null : entity.getUpdatedAt().format(TIME_FORMAT));
        try {
            dto.setState(objectMapper.readTree(entity.getStateJson()));
        } catch (JsonProcessingException e) {
            // 库里存坏了也不能让整个工作台打不开：明确返回空状态，由前端用 localStorage 兜底。
            dto.setState(null);
        }
        return dto;
    }

    private String writeJson(JsonNode state) {
        try {
            return objectMapper.writeValueAsString(state);
        } catch (JsonProcessingException e) {
            throw new BusinessException(400, "工作台状态序列化失败");
        }
    }

    /** 结构化写的结果：业务值 + 写后的 version，方便接口回传给前端。 */
    @Getter
    public static class StateMutation<T> {
        private final T value;
        private final Integer version;
        private final LocalDateTime updatedAt;

        public StateMutation(T value, Integer version, LocalDateTime updatedAt) {
            this.value = value;
            this.version = version;
            this.updatedAt = updatedAt;
        }
    }
}
